#!/usr/bin/env python3
"""
================================================================================
LLDP TOPOLOGY DISCOVERY MODULE
================================================================================

Integrates with FTDistributedController to provide:
- LLDP-based link discovery between switches
- Topology state stored in Redis (shared across controllers)
- Link failure detection via LLDP timeout
- Topology sync during controller failover

LLDP FLOW:
----------
1. MASTER sends LLDP packets out each switch port periodically
2. When switch B receives LLDP from switch A, it sends packet-in to controller
3. Controller parses LLDP, discovers link: A:portX <-> B:portY
4. Link stored in Redis with timestamp
5. If no LLDP received for LINK_TIMEOUT, link marked as DOWN

REDIS KEYS:
-----------
    sdn:topology:links          - Hash of all discovered links
    sdn:topology:ports:{dpid}   - Hash of port info per switch
    sdn:topology:graph          - Adjacency list representation

Author: CMPE210 SDN Project Team
================================================================================
"""

import struct
import time
import json
from typing import Dict, List, Tuple, Optional, Set

from ryu.lib.packet import packet, ethernet, lldp, ether_types
from ryu.lib import hub


class LLDPConfig:
    """LLDP-specific configuration."""
    
    # Timing
    LLDP_SEND_INTERVAL = 5       # seconds between LLDP sends
    LINK_TIMEOUT = 15            # seconds before marking link DOWN
    
    # Redis keys
    KEY_TOPOLOGY_LINKS = "sdn:topology:links"
    KEY_TOPOLOGY_PORTS = "sdn:topology:ports:{dpid}"
    KEY_TOPOLOGY_GRAPH = "sdn:topology:graph"
    KEY_TOPOLOGY_EVENTS = "sdn:topology:events"
    
    # LLDP settings
    LLDP_DST_MAC = "01:80:c2:00:00:0e"  # Standard LLDP multicast address
    LLDP_ETHERTYPE = 0x88cc


class TopologyDiscovery:
    """
    LLDP-based topology discovery engine.
    
    Designed to work alongside FTDistributedController.
    Only MASTER sends LLDP packets, but all controllers can parse incoming LLDP.
    """
    
    def __init__(self, controller):
        """
        Initialize topology discovery.
        
        Args:
            controller: Reference to FTDistributedController instance
        """
        self.ctrl = controller
        self.redis = controller.redis
        self.logger = controller.logger
        
        # Local state (also backed by Redis)
        self.links: Dict[str, dict] = {}  # link_id -> link_info
        self.ports: Dict[int, Dict[int, dict]] = {}  # dpid -> {port_no -> port_info}
        
        # Track which ports we've sent LLDP on
        self.lldp_sent_times: Dict[str, float] = {}  # "dpid:port" -> timestamp
        
        self.logger.info("[TOPO] Topology discovery module initialized")
    
    # ==========================================================================
    # LLDP PACKET GENERATION
    # ==========================================================================
    
    def create_lldp_packet(self, dpid: int, port_no: int, port_mac: str) -> bytes:
        """
        Create an LLDP packet for a specific switch port.
        
        The LLDP packet contains:
        - Chassis ID: switch DPID
        - Port ID: port number
        - TTL: how long this info is valid
        
        Args:
            dpid: Switch datapath ID
            port_no: Port number
            port_mac: MAC address of the port
            
        Returns:
            Raw packet bytes ready to send
        """
        pkt = packet.Packet()
        
        # Ethernet header
        eth = ethernet.ethernet(
            dst=LLDPConfig.LLDP_DST_MAC,
            src=port_mac,
            ethertype=ether_types.ETH_TYPE_LLDP
        )
        pkt.add_protocol(eth)
        
        # LLDP payload
        # Chassis ID TLV - using DPID
        chassis_id = lldp.ChassisID(
            subtype=lldp.ChassisID.SUB_LOCALLY_ASSIGNED,
            chassis_id=str(dpid).encode('utf-8')
        )
        
        # Port ID TLV - using port number
        port_id = lldp.PortID(
            subtype=lldp.PortID.SUB_LOCALLY_ASSIGNED,
            port_id=str(port_no).encode('utf-8')
        )
        
        # TTL TLV
        ttl = lldp.TTL(ttl=LLDPConfig.LINK_TIMEOUT)
        
        # System name (optional but useful for debugging)
        system_name = lldp.SystemName(
            system_name=f"ctrl:{self.ctrl.controller_id}".encode('utf-8')
        )
        
        # End TLV
        end = lldp.End()
        
        # Build LLDP PDU
        lldp_pkt = lldp.lldp(tlvs=[chassis_id, port_id, ttl, system_name, end])
        pkt.add_protocol(lldp_pkt)
        
        pkt.serialize()
        return pkt.data
    
    def send_lldp_packet(self, datapath, port_no: int, port_mac: str):
        """
        Send an LLDP packet out a specific port.
        
        Args:
            datapath: Ryu datapath object
            port_no: Port to send from
            port_mac: MAC address of the port
        """
        dpid = datapath.id
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        
        # Don't send on special ports
        if port_no > ofproto.OFPP_MAX:
            return
        
        # Create LLDP packet
        lldp_data = self.create_lldp_packet(dpid, port_no, port_mac)
        
        # Send packet out
        actions = [parser.OFPActionOutput(port_no)]
        out = parser.OFPPacketOut(
            datapath=datapath,
            buffer_id=ofproto.OFP_NO_BUFFER,
            in_port=ofproto.OFPP_CONTROLLER,
            actions=actions,
            data=lldp_data
        )
        datapath.send_msg(out)
        
        # Track send time
        key = f"{dpid}:{port_no}"
        self.lldp_sent_times[key] = time.time()
        
        self.logger.debug("[TOPO] LLDP sent: dpid=%s port=%d", dpid, port_no)
    
    def send_lldp_all_ports(self, datapath):
        """
        Send LLDP packets out all ports of a switch.
        
        Args:
            datapath: Ryu datapath object
        """
        dpid = datapath.id
        
        # Get port info from stored state
        if dpid not in self.ports:
            self.logger.warning("[TOPO] No port info for dpid=%s", dpid)
            return
        
        for port_no, port_info in self.ports[dpid].items():
            if port_info.get('state') == 'DOWN':
                continue
            port_mac = port_info.get('hw_addr', '00:00:00:00:00:01')
            self.send_lldp_packet(datapath, port_no, port_mac)
    
    # ==========================================================================
    # LLDP PACKET PARSING
    # ==========================================================================
    
    def parse_lldp_packet(self, pkt_data: bytes) -> Optional[Tuple[int, int]]:
        """
        Parse an LLDP packet and extract source switch/port.
        
        Args:
            pkt_data: Raw packet data
            
        Returns:
            Tuple of (source_dpid, source_port) or None if parse fails
        """
        pkt = packet.Packet(pkt_data)
        
        # Get Ethernet header
        eth = pkt.get_protocol(ethernet.ethernet)
        if not eth or eth.ethertype != ether_types.ETH_TYPE_LLDP:
            return None
        
        # Get LLDP payload
        lldp_pkt = pkt.get_protocol(lldp.lldp)
        if not lldp_pkt:
            return None
        
        # Extract Chassis ID (source DPID)
        src_dpid = None
        src_port = None
        
        for tlv in lldp_pkt.tlvs:
            if isinstance(tlv, lldp.ChassisID):
                try:
                    src_dpid = int(tlv.chassis_id.decode('utf-8'))
                except (ValueError, AttributeError):
                    self.logger.warning("[TOPO] Failed to parse chassis ID")
                    return None
                    
            elif isinstance(tlv, lldp.PortID):
                try:
                    src_port = int(tlv.port_id.decode('utf-8'))
                except (ValueError, AttributeError):
                    self.logger.warning("[TOPO] Failed to parse port ID")
                    return None
        
        if src_dpid is not None and src_port is not None:
            return (src_dpid, src_port)
        
        return None
    
    def handle_lldp_packet_in(self, dpid: int, in_port: int, pkt_data: bytes):
        """
        Handle an incoming LLDP packet and discover/update link.
        
        Args:
            dpid: Switch that received the packet
            in_port: Port that received the packet
            pkt_data: Raw packet data
        """
        # Parse LLDP to get source switch/port
        result = self.parse_lldp_packet(pkt_data)
        if not result:
            return
        
        src_dpid, src_port = result
        
        # Discovered link: src_dpid:src_port <-> dpid:in_port
        self.logger.info("[TOPO] Link discovered: s%d:p%d <-> s%d:p%d",
                        src_dpid, src_port, dpid, in_port)
        
        # Add/update link
        self._add_link(src_dpid, src_port, dpid, in_port)
    
    # ==========================================================================
    # LINK MANAGEMENT
    # ==========================================================================
    
    def _make_link_id(self, dpid1: int, port1: int, dpid2: int, port2: int) -> str:
        """Create canonical link ID (smaller dpid first for consistency)."""
        if (dpid1, port1) < (dpid2, port2):
            return f"{dpid1}:{port1}-{dpid2}:{port2}"
        else:
            return f"{dpid2}:{port2}-{dpid1}:{port1}"
    
    def _add_link(self, src_dpid: int, src_port: int, dst_dpid: int, dst_port: int):
        """
        Add or update a discovered link.
        
        Args:
            src_dpid: Source switch DPID
            src_port: Source port number
            dst_dpid: Destination switch DPID  
            dst_port: Destination port number
        """
        link_id = self._make_link_id(src_dpid, src_port, dst_dpid, dst_port)
        
        link_info = {
            'link_id': link_id,
            'src_dpid': src_dpid,
            'src_port': src_port,
            'dst_dpid': dst_dpid,
            'dst_port': dst_port,
            'state': 'UP',
            'discovered_at': time.time(),
            'last_seen': time.time(),
            'discovered_by': self.ctrl.controller_id
        }
        
        # Check if this is a new link
        is_new = link_id not in self.links
        
        # Update local state
        self.links[link_id] = link_info
        
        # Update Redis
        self.redis.hset(
            LLDPConfig.KEY_TOPOLOGY_LINKS,
            link_id,
            json.dumps(link_info)
        )
        
        # Update graph
        self._update_graph(src_dpid, src_port, dst_dpid, dst_port)
        
        # Log event
        if is_new:
            self._log_topology_event(
                f"Link UP: s{src_dpid}:p{src_port} <-> s{dst_dpid}:p{dst_port}"
            )
    
    def _remove_link(self, link_id: str):
        """Remove a link (mark as DOWN)."""
        if link_id in self.links:
            link_info = self.links[link_id]
            link_info['state'] = 'DOWN'
            link_info['down_at'] = time.time()
            
            self.redis.hset(
                LLDPConfig.KEY_TOPOLOGY_LINKS,
                link_id,
                json.dumps(link_info)
            )
            
            self._log_topology_event(
                f"Link DOWN: s{link_info['src_dpid']}:p{link_info['src_port']} <-> "
                f"s{link_info['dst_dpid']}:p{link_info['dst_port']}"
            )
            
            self.logger.warning("[TOPO] Link DOWN: %s", link_id)
    
    def _update_graph(self, src_dpid: int, src_port: int, dst_dpid: int, dst_port: int):
        """Update the adjacency graph in Redis."""
        # Get current graph
        graph_json = self.redis.get(LLDPConfig.KEY_TOPOLOGY_GRAPH)
        if graph_json:
            graph = json.loads(graph_json)
        else:
            graph = {}
        
        # Add edges (bidirectional)
        src_key = str(src_dpid)
        dst_key = str(dst_dpid)
        
        if src_key not in graph:
            graph[src_key] = {}
        if dst_key not in graph:
            graph[dst_key] = {}
        
        # Store: graph[dpid][neighbor_dpid] = {"local_port": X, "remote_port": Y}
        graph[src_key][dst_key] = {
            "local_port": src_port,
            "remote_port": dst_port
        }
        graph[dst_key][src_key] = {
            "local_port": dst_port,
            "remote_port": src_port
        }
        
        # Save back to Redis
        self.redis.set(LLDPConfig.KEY_TOPOLOGY_GRAPH, json.dumps(graph))
    
    # ==========================================================================
    # PORT MANAGEMENT
    # ==========================================================================
    
    def update_port_info(self, dpid: int, port_no: int, hw_addr: str, 
                         state: str = 'UP', name: str = ''):
        """
        Store port information for a switch.
        
        Args:
            dpid: Switch DPID
            port_no: Port number
            hw_addr: Hardware MAC address
            state: Port state ('UP' or 'DOWN')
            name: Port name (optional)
        """
        if dpid not in self.ports:
            self.ports[dpid] = {}
        
        self.ports[dpid][port_no] = {
            'port_no': port_no,
            'hw_addr': hw_addr,
            'state': state,
            'name': name,
            'updated_at': time.time()
        }
        
        # Store in Redis
        key = LLDPConfig.KEY_TOPOLOGY_PORTS.format(dpid=dpid)
        self.redis.hset(key, port_no, json.dumps(self.ports[dpid][port_no]))
        
        self.logger.debug("[TOPO] Port updated: dpid=%s port=%d mac=%s state=%s",
                         dpid, port_no, hw_addr, state)
    
    def handle_port_status(self, dpid: int, port_no: int, reason: str, state: str):
        """
        Handle port status change event.
        
        Args:
            dpid: Switch DPID
            port_no: Port number
            reason: ADD, DELETE, or MODIFY
            state: UP or DOWN
        """
        self.logger.info("[TOPO] Port status: dpid=%s port=%d reason=%s state=%s",
                        dpid, port_no, reason, state)
        
        if reason == 'DELETE' or state == 'DOWN':
            # Check if any links use this port
            for link_id, link_info in list(self.links.items()):
                if ((link_info['src_dpid'] == dpid and link_info['src_port'] == port_no) or
                    (link_info['dst_dpid'] == dpid and link_info['dst_port'] == port_no)):
                    self._remove_link(link_id)
    
    # ==========================================================================
    # LINK TIMEOUT DETECTION
    # ==========================================================================
    
    def check_link_timeouts(self):
        """
        Check for links that haven't received LLDP recently.
        Called periodically by the main controller.
        """
        now = time.time()
        
        for link_id, link_info in list(self.links.items()):
            if link_info['state'] != 'UP':
                continue
            
            last_seen = link_info.get('last_seen', 0)
            if now - last_seen > LLDPConfig.LINK_TIMEOUT:
                self._remove_link(link_id)
    
    # ==========================================================================
    # TOPOLOGY SYNC (FOR FAILOVER)
    # ==========================================================================
    
    def sync_from_redis(self):
        """
        Load topology state from Redis.
        Called when a new master takes over.
        """
        self.logger.info("[TOPO] Syncing topology from Redis...")
        
        # Load links
        links_data = self.redis.hgetall(LLDPConfig.KEY_TOPOLOGY_LINKS)
        for link_id, link_json in links_data.items():
            try:
                self.links[link_id] = json.loads(link_json)
            except json.JSONDecodeError:
                continue
        
        # Load ports for each known switch
        for dpid in self.ctrl.datapaths.keys():
            key = LLDPConfig.KEY_TOPOLOGY_PORTS.format(dpid=dpid)
            ports_data = self.redis.hgetall(key)
            
            if dpid not in self.ports:
                self.ports[dpid] = {}
            
            for port_no, port_json in ports_data.items():
                try:
                    self.ports[dpid][int(port_no)] = json.loads(port_json)
                except (json.JSONDecodeError, ValueError):
                    continue
        
        self.logger.info("[TOPO] Synced %d links, %d switches",
                        len(self.links), len(self.ports))
    
    # ==========================================================================
    # TOPOLOGY QUERIES
    # ==========================================================================
    
    def get_links(self, state: str = None) -> List[dict]:
        """Get all links, optionally filtered by state."""
        if state:
            return [l for l in self.links.values() if l.get('state') == state]
        return list(self.links.values())
    
    def get_neighbors(self, dpid: int) -> List[Tuple[int, int, int]]:
        """
        Get all neighbors of a switch.
        
        Returns:
            List of (neighbor_dpid, local_port, remote_port) tuples
        """
        neighbors = []
        for link in self.links.values():
            if link['state'] != 'UP':
                continue
            if link['src_dpid'] == dpid:
                neighbors.append((link['dst_dpid'], link['src_port'], link['dst_port']))
            elif link['dst_dpid'] == dpid:
                neighbors.append((link['src_dpid'], link['dst_port'], link['src_port']))
        return neighbors
    
    def get_path(self, src_dpid: int, dst_dpid: int) -> Optional[List[int]]:
        """
        Find shortest path between two switches using BFS.
        
        Returns:
            List of DPIDs representing the path, or None if no path exists
        """
        if src_dpid == dst_dpid:
            return [src_dpid]
        
        # Build adjacency from current links
        adj: Dict[int, Set[int]] = {}
        for link in self.links.values():
            if link['state'] != 'UP':
                continue
            src = link['src_dpid']
            dst = link['dst_dpid']
            if src not in adj:
                adj[src] = set()
            if dst not in adj:
                adj[dst] = set()
            adj[src].add(dst)
            adj[dst].add(src)
        
        # BFS
        from collections import deque
        queue = deque([(src_dpid, [src_dpid])])
        visited = {src_dpid}
        
        while queue:
            node, path = queue.popleft()
            
            for neighbor in adj.get(node, []):
                if neighbor == dst_dpid:
                    return path + [neighbor]
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, path + [neighbor]))
        
        return None  # No path found
    
    # ==========================================================================
    # LOGGING
    # ==========================================================================
    
    def _log_topology_event(self, message: str):
        """Log topology event to Redis."""
        event = {
            'timestamp': time.time(),
            'controller': self.ctrl.controller_id,
            'message': message
        }
        self.redis.lpush(LLDPConfig.KEY_TOPOLOGY_EVENTS, json.dumps(event))
        self.redis.ltrim(LLDPConfig.KEY_TOPOLOGY_EVENTS, 0, 99)  # Keep last 100
    
    def print_topology(self):
        """Print current topology for debugging."""
        print("\n" + "=" * 60)
        print("  TOPOLOGY STATE")
        print("=" * 60)
        
        print("\n📡 SWITCHES:")
        for dpid, ports in self.ports.items():
            print(f"  Switch {dpid}: {len(ports)} ports")
            for port_no, info in ports.items():
                state = info.get('state', '?')
                mac = info.get('hw_addr', '?')
                print(f"    Port {port_no}: {mac} [{state}]")
        
        print("\n🔗 LINKS:")
        for link_id, info in self.links.items():
            state = info.get('state', '?')
            icon = "✓" if state == 'UP' else "✗"
            print(f"  {icon} s{info['src_dpid']}:p{info['src_port']} <-> "
                  f"s{info['dst_dpid']}:p{info['dst_port']} [{state}]")
        
        print("=" * 60)


# ==============================================================================
# LLDP LOOP HANDLER (spawned by controller)
# ==============================================================================

def lldp_loop(topo: TopologyDiscovery, controller):
    """
    Main LLDP loop - sends LLDP packets periodically.
    Only runs when controller is MASTER.
    
    Args:
        topo: TopologyDiscovery instance
        controller: FTDistributedController instance
    """
    controller.logger.info("[TOPO] Starting LLDP loop")
    
    while True:
        try:
            if controller.is_master:
                # Send LLDP out all ports of all switches
                for dpid, dp in controller.datapaths.items():
                    topo.send_lldp_all_ports(dp)
                
                # Check for link timeouts
                topo.check_link_timeouts()
            
        except Exception as e:
            controller.logger.error("[TOPO] LLDP loop error: %s", e)
        
        hub.sleep(LLDPConfig.LLDP_SEND_INTERVAL)

#!/usr/bin/env python3
"""
================================================================================
FAULT-TOLERANT DISTRIBUTED SDN CONTROLLER WITH LLDP TOPOLOGY DISCOVERY
================================================================================

Version: 2.0.0 - Added LLDP Topology Discovery
Author: CMPE210 SDN Project Team
================================================================================
"""

import redis
import json
import time
import os
from typing import Dict, Optional, Any, List, Tuple, Set
from collections import deque

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, DEAD_DISPATCHER, set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet, ether_types, lldp
from ryu.lib import hub


# ==============================================================================
# CONFIGURATION
# ==============================================================================

class Config:
    REDIS_HOST = '127.0.0.1'
    REDIS_PORT = 6379
    REDIS_DB = 0
    MASTER_PRIORITY = 100
    HEARTBEAT_INTERVAL = 1
    HEARTBEAT_TIMEOUT = 3
    LOCK_TTL = 5
    FLOW_IDLE_TIMEOUT = 10
    FLOW_HARD_TIMEOUT = 30
    LLDP_SEND_INTERVAL = 5
    LLDP_LINK_TIMEOUT = 15
    LLDP_DST_MAC = "01:80:c2:00:00:0e"
    
    KEY_MASTER_LOCK = "sdn:master:lock"
    KEY_MASTER_HEARTBEAT = "sdn:master:heartbeat"
    KEY_MASTER_ID = "sdn:master:id"
    KEY_MASTER_PRIORITY = "sdn:master:priority"
    KEY_CONTROLLERS = "sdn:controllers"
    KEY_MAC_TABLE = "sdn:mac:{dpid}"
    KEY_EVENTS = "sdn:events"
    KEY_GENERATION_ID = "sdn:generation_id"
    KEY_TOPO_LINKS = "sdn:topology:links"
    KEY_TOPO_PORTS = "sdn:topology:ports:{dpid}"
    KEY_TOPO_GRAPH = "sdn:topology:graph"
    KEY_TOPO_EVENTS = "sdn:topology:events"


# ==============================================================================
# TOPOLOGY DISCOVERY
# ==============================================================================

class TopologyDiscovery:
    def __init__(self, controller):
        self.ctrl = controller
        self.redis = controller.redis
        self.logger = controller.logger
        self.links: Dict[str, dict] = {}
        self.ports: Dict[int, Dict[int, dict]] = {}
        self.logger.info("[TOPO] Topology discovery initialized")
    
    def create_lldp_packet(self, dpid: int, port_no: int, port_mac: str) -> bytes:
        pkt = packet.Packet()
        eth = ethernet.ethernet(dst=Config.LLDP_DST_MAC, src=port_mac,
                               ethertype=ether_types.ETH_TYPE_LLDP)
        pkt.add_protocol(eth)
        
        chassis_id = lldp.ChassisID(subtype=lldp.ChassisID.SUB_LOCALLY_ASSIGNED,
                                    chassis_id=str(dpid).encode('utf-8'))
        port_id = lldp.PortID(subtype=lldp.PortID.SUB_LOCALLY_ASSIGNED,
                              port_id=str(port_no).encode('utf-8'))
        ttl = lldp.TTL(ttl=Config.LLDP_LINK_TIMEOUT)
        end = lldp.End()
        
        lldp_pkt = lldp.lldp(tlvs=[chassis_id, port_id, ttl, end])
        pkt.add_protocol(lldp_pkt)
        pkt.serialize()
        return pkt.data
    
    def send_lldp_packet(self, datapath, port_no: int, port_mac: str):
        dpid = datapath.id
        ofproto = datapath.ofproto
        parser = datapath.ofproto_parser
        
        if port_no > ofproto.OFPP_MAX:
            return
        
        lldp_data = self.create_lldp_packet(dpid, port_no, port_mac)
        actions = [parser.OFPActionOutput(port_no)]
        out = parser.OFPPacketOut(datapath=datapath, buffer_id=ofproto.OFP_NO_BUFFER,
                                  in_port=ofproto.OFPP_CONTROLLER, actions=actions, data=lldp_data)
        datapath.send_msg(out)
    
    def send_lldp_all_ports(self, datapath):
        dpid = datapath.id
        if dpid not in self.ports:
            return
        for port_no, port_info in self.ports[dpid].items():
            if port_info.get('state') == 'DOWN':
                continue
            port_mac = port_info.get('hw_addr', '00:00:00:00:00:01')
            self.send_lldp_packet(datapath, port_no, port_mac)
    
    def parse_lldp_packet(self, pkt_data: bytes) -> Optional[Tuple[int, int]]:
        pkt = packet.Packet(pkt_data)
        eth = pkt.get_protocol(ethernet.ethernet)
        if not eth or eth.ethertype != ether_types.ETH_TYPE_LLDP:
            return None
        
        lldp_pkt = pkt.get_protocol(lldp.lldp)
        if not lldp_pkt:
            return None
        
        src_dpid, src_port = None, None
        for tlv in lldp_pkt.tlvs:
            if isinstance(tlv, lldp.ChassisID):
                try:
                    src_dpid = int(tlv.chassis_id.decode('utf-8'))
                except:
                    return None
            elif isinstance(tlv, lldp.PortID):
                try:
                    src_port = int(tlv.port_id.decode('utf-8'))
                except:
                    return None
        
        return (src_dpid, src_port) if src_dpid and src_port else None
    
    def handle_lldp_packet_in(self, dpid: int, in_port: int, pkt_data: bytes):
        result = self.parse_lldp_packet(pkt_data)
        if not result:
            return
        src_dpid, src_port = result
        self.logger.info("[TOPO] ✓ Link: s%d:p%d <-> s%d:p%d", src_dpid, src_port, dpid, in_port)
        self._add_link(src_dpid, src_port, dpid, in_port)
    
    def _make_link_id(self, dpid1: int, port1: int, dpid2: int, port2: int) -> str:
        if (dpid1, port1) < (dpid2, port2):
            return f"{dpid1}:{port1}-{dpid2}:{port2}"
        return f"{dpid2}:{port2}-{dpid1}:{port1}"
    
    def _add_link(self, src_dpid: int, src_port: int, dst_dpid: int, dst_port: int):
        link_id = self._make_link_id(src_dpid, src_port, dst_dpid, dst_port)
        link_info = {
            'link_id': link_id, 'src_dpid': src_dpid, 'src_port': src_port,
            'dst_dpid': dst_dpid, 'dst_port': dst_port, 'state': 'UP',
            'discovered_at': self.links.get(link_id, {}).get('discovered_at', time.time()),
            'last_seen': time.time(), 'discovered_by': self.ctrl.controller_id
        }
        is_new = link_id not in self.links or self.links[link_id].get('state') != 'UP'
        self.links[link_id] = link_info
        self.redis.hset(Config.KEY_TOPO_LINKS, link_id, json.dumps(link_info))
        self._update_graph(src_dpid, src_port, dst_dpid, dst_port)
        if is_new:
            self._log_topo_event(f"Link UP: s{src_dpid}:p{src_port} <-> s{dst_dpid}:p{dst_port}")
    
    def _remove_link(self, link_id: str):
        if link_id not in self.links or self.links[link_id].get('state') == 'DOWN':
            return
        link_info = self.links[link_id]
        link_info['state'] = 'DOWN'
        link_info['down_at'] = time.time()
        self.redis.hset(Config.KEY_TOPO_LINKS, link_id, json.dumps(link_info))
        self._log_topo_event(f"Link DOWN: s{link_info['src_dpid']}:p{link_info['src_port']} <-> s{link_info['dst_dpid']}:p{link_info['dst_port']}")
        self.logger.warning("[TOPO] ✗ Link DOWN: %s", link_id)
    
    def _update_graph(self, src_dpid: int, src_port: int, dst_dpid: int, dst_port: int):
        graph_json = self.redis.get(Config.KEY_TOPO_GRAPH)
        graph = json.loads(graph_json) if graph_json else {}
        src_key, dst_key = str(src_dpid), str(dst_dpid)
        graph.setdefault(src_key, {})[dst_key] = {"local_port": src_port, "remote_port": dst_port}
        graph.setdefault(dst_key, {})[src_key] = {"local_port": dst_port, "remote_port": src_port}
        self.redis.set(Config.KEY_TOPO_GRAPH, json.dumps(graph))
    
    def update_port_info(self, dpid: int, port_no: int, hw_addr: str, state: str = 'UP', name: str = ''):
        self.ports.setdefault(dpid, {})[port_no] = {
            'port_no': port_no, 'hw_addr': hw_addr, 'state': state, 'name': name, 'updated_at': time.time()
        }
        key = Config.KEY_TOPO_PORTS.format(dpid=dpid)
        self.redis.hset(key, port_no, json.dumps(self.ports[dpid][port_no]))
    
    def handle_port_status(self, dpid: int, port_no: int, reason: str, state: str):
        self.logger.info("[TOPO] Port status: s%d:p%d %s -> %s", dpid, port_no, reason, state)
        if reason == 'DELETE' or state == 'DOWN':
            for link_id, link_info in list(self.links.items()):
                if ((link_info['src_dpid'] == dpid and link_info['src_port'] == port_no) or
                    (link_info['dst_dpid'] == dpid and link_info['dst_port'] == port_no)):
                    self._remove_link(link_id)
    
    def check_link_timeouts(self):
        now = time.time()
        for link_id, link_info in list(self.links.items()):
            if link_info['state'] == 'UP' and now - link_info.get('last_seen', 0) > Config.LLDP_LINK_TIMEOUT:
                self._remove_link(link_id)
    
    def sync_from_redis(self):
        self.logger.info("[TOPO] Syncing topology from Redis...")
        links_data = self.redis.hgetall(Config.KEY_TOPO_LINKS)
        for link_id, link_json in links_data.items():
            try:
                self.links[link_id] = json.loads(link_json)
            except:
                continue
        for dpid in self.ctrl.datapaths.keys():
            key = Config.KEY_TOPO_PORTS.format(dpid=dpid)
            ports_data = self.redis.hgetall(key)
            self.ports.setdefault(dpid, {})
            for port_no, port_json in ports_data.items():
                try:
                    self.ports[dpid][int(port_no)] = json.loads(port_json)
                except:
                    continue
        up_links = sum(1 for l in self.links.values() if l.get('state') == 'UP')
        self.logger.info("[TOPO] Synced: %d links (%d UP)", len(self.links), up_links)
    
    def get_links(self, state: str = None) -> List[dict]:
        return [l for l in self.links.values() if not state or l.get('state') == state]
    
    def get_shortest_path(self, src_dpid: int, dst_dpid: int) -> Optional[List[int]]:
        if src_dpid == dst_dpid:
            return [src_dpid]
        adj: Dict[int, Set[int]] = {}
        for link in self.links.values():
            if link['state'] != 'UP':
                continue
            src, dst = link['src_dpid'], link['dst_dpid']
            adj.setdefault(src, set()).add(dst)
            adj.setdefault(dst, set()).add(src)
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
        return None
    
    def _log_topo_event(self, message: str):
        event = {'timestamp': time.time(), 'controller': self.ctrl.controller_id, 'message': message}
        self.redis.lpush(Config.KEY_TOPO_EVENTS, json.dumps(event))
        self.redis.ltrim(Config.KEY_TOPO_EVENTS, 0, 99)


# ==============================================================================
# MAIN CONTROLLER
# ==============================================================================

class FTDistributedController(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(FTDistributedController, self).__init__(*args, **kwargs)
        
        self.controller_id = os.environ.get('CONTROLLER_ID', f'ctrl_{os.getpid()}')
        self.priority = int(os.environ.get('CONTROLLER_PRIORITY', '50'))
        self.is_master = False
        self.is_acting_master = False
        self.datapaths: Dict[int, Any] = {}
        self.generation_id = 0
        self.start_time = time.time()
        self.switch_connected = False
        self.pending_master = False
        self.last_tablemiss_refresh = 0.0
        self.stats = {'packets_in': 0, 'flows_installed': 0, 'failovers': 0, 'role_changes': 0}
        
        self.redis = self._connect_redis()
        self._print_banner()
        self._validate_priority()
        self._init_generation_id()
        self._register_controller()
        self._initialize_role()
        
        self.topology = TopologyDiscovery(self)
        hub.spawn(self._role_monitor_loop)
        hub.spawn(self._lldp_loop)

    def _connect_redis(self) -> redis.Redis:
        r = redis.Redis(host=Config.REDIS_HOST, port=Config.REDIS_PORT, db=Config.REDIS_DB, decode_responses=True)
        r.ping()
        return r

    def _print_banner(self):
        self.logger.info("=" * 70)
        self.logger.info("  FT DISTRIBUTED SDN CONTROLLER v2.0 + LLDP TOPOLOGY")
        self.logger.info("=" * 70)
        self.logger.info("  ID: %s | Priority: %d | LLDP: %ds interval",
                        self.controller_id, self.priority, Config.LLDP_SEND_INTERVAL)
        self.logger.info("=" * 70)

    def _validate_priority(self):
        # Only check for conflict if TWO priority=100 controllers exist simultaneously
        # Don't downgrade if we're the returning designated master
        if self.priority == Config.MASTER_PRIORITY:
            existing = self.redis.get(Config.KEY_MASTER_ID)
            existing_priority = self.redis.get(Config.KEY_MASTER_PRIORITY)
            heartbeat = self.redis.get(Config.KEY_MASTER_HEARTBEAT)
            
            if existing and existing != self.controller_id and heartbeat:
                if time.time() - float(heartbeat) < Config.HEARTBEAT_TIMEOUT:
                    # Check if existing master is also priority=100 (true conflict)
                    # or just an acting master (priority < 100) who should yield
                    if existing_priority and int(existing_priority) == Config.MASTER_PRIORITY:
                        self.logger.error("!" * 60)
                        self.logger.error("CONFLICT: Another priority=100 MASTER active!")
                        self.logger.error("Existing master: %s", existing)
                        self.logger.error("Starting as SLAVE with reduced priority")
                        self.logger.error("!" * 60)
                        self.priority = 99
                    else:
                        # Existing master is acting master - we will reclaim
                        self.logger.info("=" * 60)
                        self.logger.info("Acting master %s detected - will reclaim MASTER role", existing)
                        self.logger.info("=" * 60)

    def _init_generation_id(self):
        for _ in range(3):
            self.generation_id = self.redis.incr(Config.KEY_GENERATION_ID)

    def _get_fresh_generation_id(self):
        for _ in range(5):
            self.generation_id = self.redis.incr(Config.KEY_GENERATION_ID)
        return self.generation_id

    def _register_controller(self):
        info = {'id': self.controller_id, 'priority': self.priority, 'started_at': self.start_time,
                'last_seen': time.time(), 'pid': os.getpid(), 'role': 'INITIALIZING'}
        self.redis.hset(Config.KEY_CONTROLLERS, self.controller_id, json.dumps(info))

    def _initialize_role(self):
        if self.priority == Config.MASTER_PRIORITY:
            if self.redis.get(Config.KEY_MASTER_ID) and self._is_master_alive():
                self.pending_master = True
                self._become_slave()
            else:
                self._become_master(designated=True)
        else:
            if not self._is_master_alive() and self._should_promote():
                self._become_master(designated=False)
            else:
                self._become_slave()

    def _ts(self) -> str:
        role = "MASTER" if self.is_master else ("ACTING-MASTER" if self.is_acting_master else "SLAVE")
        return f"[{self.controller_id}|{role}|T+{time.time()-self.start_time:.1f}s]"

    def _log_event(self, message: str, level: str = "INFO"):
        event = {'timestamp': time.time(), 'controller': self.controller_id, 'priority': self.priority,
                 'role': 'MASTER' if self.is_master else ('ACTING-MASTER' if self.is_acting_master else 'SLAVE'),
                 'message': message, 'level': level}
        self.redis.lpush(Config.KEY_EVENTS, json.dumps(event))
        self.redis.ltrim(Config.KEY_EVENTS, 0, 199)

    def _is_master_alive(self) -> bool:
        heartbeat = self.redis.get(Config.KEY_MASTER_HEARTBEAT)
        return heartbeat and (time.time() - float(heartbeat)) < Config.HEARTBEAT_TIMEOUT

    def _should_promote(self) -> bool:
        controllers = self.redis.hgetall(Config.KEY_CONTROLLERS)
        highest_priority, highest_id = self.priority, self.controller_id
        current_master = self.redis.get(Config.KEY_MASTER_ID)
        
        for ctrl_id, info_json in controllers.items():
            try:
                info = json.loads(info_json)
                if time.time() - info.get('last_seen', 0) > Config.HEARTBEAT_TIMEOUT * 2:
                    continue
                if ctrl_id == current_master:
                    continue
                ctrl_prio = info.get('priority', 0)
                if ctrl_prio > highest_priority or (ctrl_prio == highest_priority and ctrl_id < highest_id):
                    highest_priority, highest_id = ctrl_prio, ctrl_id
            except:
                continue
        return highest_id == self.controller_id

    def _become_master(self, designated: bool = False):
        self.is_master = True
        self.is_acting_master = not designated
        self.stats['role_changes'] += 1
        self.redis.set(Config.KEY_MASTER_ID, self.controller_id)
        self.redis.set(Config.KEY_MASTER_PRIORITY, self.priority)
        self.redis.set(Config.KEY_MASTER_HEARTBEAT, time.time())
        
        role_type = "DESIGNATED MASTER" if designated else "ACTING MASTER"
        self.logger.info("%s *** BECOMING %s ***", self._ts(), role_type)
        self._log_event(f"Became {role_type}")
        
        if not designated:
            self.topology.sync_from_redis()
        
        self._request_role_all_switches(ofproto_v1_3.OFPCR_ROLE_MASTER)
        for dp in self.datapaths.values():
            self._install_table_miss_flow(dp)
            self._install_lldp_flow(dp)

    def _become_slave(self):
        was_master = self.is_master
        self.is_master = False
        self.is_acting_master = False
        if was_master:
            self.stats['role_changes'] += 1
            self.logger.info("%s --- DEMOTING TO SLAVE ---", self._ts())
            self._log_event("Demoted to SLAVE")
        else:
            self.logger.info("%s Operating as SLAVE", self._ts())
        self._request_role_all_switches(ofproto_v1_3.OFPCR_ROLE_SLAVE)

    def _request_role_all_switches(self, role):
        for dpid, dp in self.datapaths.items():
            self._send_role_request(dp, role)

    def _role_monitor_loop(self):
        while True:
            try:
                self._update_controller_status()
                if self.is_master:
                    self._master_duties()
                else:
                    self._slave_duties()
            except Exception as e:
                self.logger.error("%s Role monitor error: %s", self._ts(), e)
            hub.sleep(Config.HEARTBEAT_INTERVAL)

    def _lldp_loop(self):
        while True:
            try:
                if self.is_master and self.datapaths:
                    for dp in list(self.datapaths.values()):
                        self.topology.send_lldp_all_ports(dp)
                    self.topology.check_link_timeouts()
            except Exception as e:
                self.logger.error("%s LLDP loop error: %s", self._ts(), e)
            hub.sleep(Config.LLDP_SEND_INTERVAL)

    def _master_duties(self):
        self.redis.set(Config.KEY_MASTER_HEARTBEAT, time.time())
        if self.is_acting_master:
            # Check if a designated master (priority=100) is alive and ready
            controllers = self.redis.hgetall(Config.KEY_CONTROLLERS)
            for ctrl_id, info_json in controllers.items():
                if ctrl_id == self.controller_id:
                    continue
                try:
                    info = json.loads(info_json)
                    # Yield if designated master is alive (don't require switches)
                    if (info.get('priority') == Config.MASTER_PRIORITY and
                        time.time() - info.get('last_seen', 0) < Config.HEARTBEAT_TIMEOUT):
                        self.logger.info("%s " + "=" * 50, self._ts())
                        self.logger.info("%s Designated master %s is alive - YIELDING", self._ts(), ctrl_id)
                        self.logger.info("%s " + "=" * 50, self._ts())
                        self._log_event(f"Yielding to designated master {ctrl_id}")
                        self._become_slave()
                        return
                except:
                    continue
            if time.time() - self.last_tablemiss_refresh > 5:
                for dp in self.datapaths.values():
                    self._install_table_miss_flow(dp)
                self.last_tablemiss_refresh = time.time()

    def _slave_duties(self):
        if not self._is_master_alive():
            self.logger.warning("%s Master heartbeat timeout!", self._ts())
            self.stats['failovers'] += 1
            if self._should_promote():
                self._become_master(designated=(self.priority == Config.MASTER_PRIORITY))

    def _update_controller_status(self):
        info = {
            'id': self.controller_id, 'priority': self.priority,
            'role': 'MASTER' if self.is_master else ('ACTING-MASTER' if self.is_acting_master else 'SLAVE'),
            'started_at': self.start_time, 'last_seen': time.time(), 'pid': os.getpid(),
            'switches': list(self.datapaths.keys()), 'stats': self.stats,
            'topology': {'links_up': len(self.topology.get_links(state='UP'))}
        }
        self.redis.hset(Config.KEY_CONTROLLERS, self.controller_id, json.dumps(info))

    def _send_role_request(self, datapath, role):
        try:
            if role == datapath.ofproto.OFPCR_ROLE_MASTER:
                self._get_fresh_generation_id()
            parser = datapath.ofproto_parser
            req = parser.OFPRoleRequest(datapath, role, self.generation_id)
            datapath.send_msg(req)
        except Exception as e:
            self.logger.error("%s Role request failed: %s", self._ts(), e)

    @set_ev_cls(ofp_event.EventOFPErrorMsg, MAIN_DISPATCHER)
    def _handle_error_msg(self, ev):
        msg = ev.msg
        if msg.type == 11 and msg.code == 0:  # Role stale
            hub.spawn_after(0.5, self._retry_master_role, msg.datapath)
        elif msg.type == 1 and msg.code == 10:  # IS_SLAVE
            hub.spawn_after(0.5, self._retry_master_role, msg.datapath)

    def _retry_master_role(self, datapath):
        if not self.is_master:
            return
        for _ in range(10):
            self.generation_id = self.redis.incr(Config.KEY_GENERATION_ID)
        try:
            parser = datapath.ofproto_parser
            req = parser.OFPRoleRequest(datapath, datapath.ofproto.OFPCR_ROLE_MASTER, self.generation_id)
            datapath.send_msg(req)
            hub.spawn_after(1.0, self._install_table_miss_flow, datapath)
            hub.spawn_after(1.0, self._install_lldp_flow, datapath)
        except Exception as e:
            self.logger.error("%s Retry failed: %s", self._ts(), e)

    @set_ev_cls(ofp_event.EventOFPRoleReply, MAIN_DISPATCHER)
    def _handle_role_reply(self, ev):
        msg = ev.msg
        dp = msg.datapath
        role_map = {dp.ofproto.OFPCR_ROLE_MASTER: "MASTER", dp.ofproto.OFPCR_ROLE_SLAVE: "SLAVE"}
        self.logger.info("%s Role reply: dpid=%s role=%s", self._ts(), dp.id, role_map.get(msg.role, "?"))

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def _handle_switch_features(self, ev):
        dp = ev.msg.datapath
        dpid = dp.id
        self.logger.info("%s Switch connected: dpid=%s", self._ts(), dpid)
        self.datapaths[dpid] = dp
        self.switch_connected = True
        self._request_port_desc(dp)
        
        if self.pending_master and self.priority == Config.MASTER_PRIORITY:
            self.pending_master = False
            self._become_master(designated=True)
            return
        
        if self.is_master:
            self._send_role_request(dp, dp.ofproto.OFPCR_ROLE_MASTER)
            self._install_table_miss_flow(dp)
            self._install_lldp_flow(dp)
        else:
            self._send_role_request(dp, dp.ofproto.OFPCR_ROLE_SLAVE)

    def _request_port_desc(self, datapath):
        parser = datapath.ofproto_parser
        req = parser.OFPPortDescStatsRequest(datapath, 0)
        datapath.send_msg(req)

    @set_ev_cls(ofp_event.EventOFPPortDescStatsReply, MAIN_DISPATCHER)
    def _handle_port_desc_reply(self, ev):
        dp = ev.msg.datapath
        for port in ev.msg.body:
            if port.port_no > dp.ofproto.OFPP_MAX:
                continue
            state = 'DOWN' if port.state & dp.ofproto.OFPPS_LINK_DOWN else 'UP'
            name = port.name.decode('utf-8') if isinstance(port.name, bytes) else str(port.name)
            self.topology.update_port_info(dp.id, port.port_no, port.hw_addr, state, name)

    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def _handle_port_status(self, ev):
        msg = ev.msg
        dp = msg.datapath
        ofproto = dp.ofproto
        port = msg.desc
        reason_map = {ofproto.OFPPR_ADD: 'ADD', ofproto.OFPPR_DELETE: 'DELETE', ofproto.OFPPR_MODIFY: 'MODIFY'}
        reason = reason_map.get(msg.reason, 'UNKNOWN')
        state = 'DOWN' if port.state & ofproto.OFPPS_LINK_DOWN else 'UP'
        self.topology.handle_port_status(dp.id, port.port_no, reason, state)
        if reason != 'DELETE':
            self.topology.update_port_info(dp.id, port.port_no, port.hw_addr, state)

    @set_ev_cls(ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER])
    def _handle_state_change(self, ev):
        dp = ev.datapath
        if ev.state == DEAD_DISPATCHER and dp.id in self.datapaths:
            self.logger.info("%s Switch disconnected: dpid=%s", self._ts(), dp.id)
            del self.datapaths[dp.id]
        elif ev.state == MAIN_DISPATCHER and dp.id not in self.datapaths:
            self.datapaths[dp.id] = dp

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _handle_packet_in(self, ev):
        if not self.is_master:
            return
        self.stats['packets_in'] += 1
        
        msg = ev.msg
        dp = msg.datapath
        dpid = dp.id
        ofproto = dp.ofproto
        parser = dp.ofproto_parser
        in_port = msg.match['in_port']
        
        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocols(ethernet.ethernet)[0]
        
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            self.topology.handle_lldp_packet_in(dpid, in_port, msg.data)
            return
        
        if eth.ethertype == ether_types.ETH_TYPE_IPV6:
            return
        
        src, dst = eth.src, eth.dst
        self.redis_learn_mac(dpid, src, in_port)
        
        out_port = self.redis_get_port(dpid, dst) or ofproto.OFPP_FLOOD
        actions = [parser.OFPActionOutput(out_port)]
        
        if out_port != ofproto.OFPP_FLOOD:
            match = parser.OFPMatch(in_port=in_port, eth_src=src, eth_dst=dst)
            self._install_flow(dp, 1, match, actions, Config.FLOW_IDLE_TIMEOUT, Config.FLOW_HARD_TIMEOUT,
                              msg.buffer_id if msg.buffer_id != ofproto.OFP_NO_BUFFER else None)
            if msg.buffer_id != ofproto.OFP_NO_BUFFER:
                return
        
        data = msg.data if msg.buffer_id == ofproto.OFP_NO_BUFFER else None
        out = parser.OFPPacketOut(datapath=dp, buffer_id=msg.buffer_id, in_port=in_port, actions=actions, data=data)
        dp.send_msg(out)

    def _install_table_miss_flow(self, dp):
        ofproto = dp.ofproto
        parser = dp.ofproto_parser
        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(ofproto.OFPP_CONTROLLER, ofproto.OFPCML_NO_BUFFER)]
        self._install_flow(dp, 0, match, actions)

    def _install_lldp_flow(self, dp):
        parser = dp.ofproto_parser
        ofproto = dp.ofproto
        match = parser.OFPMatch(eth_type=ether_types.ETH_TYPE_LLDP)
        actions = [parser.OFPActionOutput(ofproto.OFPP_CONTROLLER, ofproto.OFPCML_NO_BUFFER)]
        self._install_flow(dp, 10, match, actions)

    def _install_flow(self, dp, priority, match, actions, idle_timeout=0, hard_timeout=0, buffer_id=None):
        ofproto = dp.ofproto
        parser = dp.ofproto_parser
        inst = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]
        kwargs = {'datapath': dp, 'priority': priority, 'match': match, 'instructions': inst,
                  'idle_timeout': idle_timeout, 'hard_timeout': hard_timeout}
        if buffer_id:
            kwargs['buffer_id'] = buffer_id
        dp.send_msg(parser.OFPFlowMod(**kwargs))
        self.stats['flows_installed'] += 1

    def redis_learn_mac(self, dpid: int, mac: str, port: int):
        self.redis.hset(Config.KEY_MAC_TABLE.format(dpid=dpid), mac, port)

    def redis_get_port(self, dpid: int, mac: str) -> Optional[int]:
        port = self.redis.hget(Config.KEY_MAC_TABLE.format(dpid=dpid), mac)
        return int(port) if port else None

    def redis_get_all_macs(self, dpid: int) -> Dict[str, str]:
        return self.redis.hgetall(Config.KEY_MAC_TABLE.format(dpid=dpid))


# ==============================================================================
# MONITOR UTILITY
# ==============================================================================

def monitor_redis_state():
    import sys
    r = redis.Redis(host=Config.REDIS_HOST, port=Config.REDIS_PORT, db=Config.REDIS_DB, decode_responses=True)
    
    def print_state():
        print("\n" + "=" * 70)
        print("  FT SDN CONTROLLER v2.0 - STATE")
        print("  " + time.strftime("%Y-%m-%d %H:%M:%S"))
        print("=" * 70)
        
        master_id = r.get(Config.KEY_MASTER_ID)
        heartbeat = r.get(Config.KEY_MASTER_HEARTBEAT)
        print("\n👑 MASTER")
        if master_id:
            hb_age = time.time() - float(heartbeat) if heartbeat else 999
            status = "✓ ALIVE" if hb_age < Config.HEARTBEAT_TIMEOUT else "✗ DEAD"
            print(f"  {master_id} - {hb_age:.1f}s ago {status}")
        
        print("\n📡 CONTROLLERS")
        for ctrl_id, info_json in r.hgetall(Config.KEY_CONTROLLERS).items():
            try:
                info = json.loads(info_json)
                age = time.time() - info.get('last_seen', 0)
                icon = "👑" if info.get('role') == "MASTER" else "🔹"
                print(f"  {icon} {ctrl_id} [{info.get('role')}] - {age:.0f}s ago")
            except:
                pass
        
        print("\n🗺️  TOPOLOGY")
        links = r.hgetall(Config.KEY_TOPO_LINKS)
        up, down = 0, 0
        for link_json in links.values():
            try:
                link = json.loads(link_json)
                if link.get('state') == 'UP':
                    up += 1
                    print(f"  ✓ s{link['src_dpid']}:p{link['src_port']} <-> s{link['dst_dpid']}:p{link['dst_port']}")
                else:
                    down += 1
            except:
                pass
        print(f"  Total: {up} UP, {down} DOWN")
        print("=" * 70)
    
    if len(sys.argv) > 1 and sys.argv[1] == '--watch':
        while True:
            os.system('clear')
            print_state()
            time.sleep(2)
    elif len(sys.argv) > 1 and sys.argv[1] == '--clear':
        for key in r.keys("sdn:*"):
            r.delete(key)
        print("Cleared!")
    else:
        print_state()

if __name__ == '__main__':
    monitor_redis_state()

#!/usr/bin/env python3
"""
================================================================================
Redis State Monitor for SDN Controllers v2.0
================================================================================

Watches Redis state in real-time for:
- Controller status (master/slave/acting-master)
- MAC address tables
- LLDP Topology (links, ports, graph)
- Events and topology events

Usage:
    python3 redis_monitor.py          # One-time view
    python3 redis_monitor.py --watch  # Continuous monitoring
    python3 redis_monitor.py --clear  # Clear all SDN state

Author: CMPE210 SDN Project Team
================================================================================
"""

import redis
import json
import time
import sys
import os

# ==============================================================================
# CONFIGURATION - Must match ft_distributed_controller_v2.py
# ==============================================================================

REDIS_HOST = '127.0.0.1'
REDIS_PORT = 6379
REDIS_DB = 0

# Key patterns (matching v2 controller)
KEY_MASTER_ID = "sdn:master:id"
KEY_MASTER_PRIORITY = "sdn:master:priority"
KEY_MASTER_HEARTBEAT = "sdn:master:heartbeat"
KEY_CONTROLLERS = "sdn:controllers"
KEY_MAC_TABLE = "sdn:mac:{dpid}"          # v2 format
KEY_MAC_TABLE_OLD = "sdn:mac_table:{dpid}" # v1 format (backward compat)
KEY_EVENTS = "sdn:events"
KEY_GENERATION_ID = "sdn:generation_id"

# Topology keys (new in v2)
KEY_TOPO_LINKS = "sdn:topology:links"
KEY_TOPO_PORTS = "sdn:topology:ports:{dpid}"
KEY_TOPO_GRAPH = "sdn:topology:graph"
KEY_TOPO_EVENTS = "sdn:topology:events"

# Timing
HEARTBEAT_TIMEOUT = 3  # seconds


# ==============================================================================
# HELPER FUNCTIONS
# ==============================================================================

def clear_screen():
    os.system('clear' if os.name == 'posix' else 'cls')


def format_time_ago(timestamp):
    """Format timestamp as 'X seconds ago'."""
    if not timestamp:
        return "never"
    try:
        elapsed = time.time() - float(timestamp)
        if elapsed < 60:
            return f"{elapsed:.1f}s ago"
        elif elapsed < 3600:
            return f"{elapsed/60:.1f}m ago"
        else:
            return f"{elapsed/3600:.1f}h ago"
    except:
        return "unknown"


# ==============================================================================
# STATE RETRIEVAL
# ==============================================================================

def get_state(r):
    """Get current state from Redis."""
    state = {
        'master': {},
        'controllers': {},
        'mac_tables': {},
        'topology': {
            'links': [],
            'graph': {},
        },
        'events': [],
        'topo_events': [],
    }
    
    # Master info
    state['master'] = {
        'id': r.get(KEY_MASTER_ID),
        'priority': r.get(KEY_MASTER_PRIORITY),
        'heartbeat': r.get(KEY_MASTER_HEARTBEAT),
        'generation_id': r.get(KEY_GENERATION_ID),
    }
    
    # Controllers
    controllers = r.hgetall(KEY_CONTROLLERS)
    for ctrl_id, status_json in controllers.items():
        try:
            state['controllers'][ctrl_id] = json.loads(status_json)
        except:
            state['controllers'][ctrl_id] = {'raw': status_json}
    
    # MAC tables (check both v1 and v2 key formats)
    for key in r.keys("sdn:mac:*"):
        if "topology" not in key:  # Skip topology keys
            dpid = key.split(":")[-1]
            state['mac_tables'][dpid] = r.hgetall(key)
    
    # Also check old format
    for key in r.keys("sdn:mac_table:*"):
        dpid = key.split(":")[-1]
        if dpid not in state['mac_tables']:
            state['mac_tables'][dpid] = r.hgetall(key)
    
    # Topology links
    links_data = r.hgetall(KEY_TOPO_LINKS)
    for link_id, link_json in links_data.items():
        try:
            state['topology']['links'].append(json.loads(link_json))
        except:
            pass
    
    # Topology graph
    graph_json = r.get(KEY_TOPO_GRAPH)
    if graph_json:
        try:
            state['topology']['graph'] = json.loads(graph_json)
        except:
            pass
    
    # Events
    events = r.lrange(KEY_EVENTS, 0, 9)
    for event in events:
        try:
            state['events'].append(json.loads(event))
        except:
            state['events'].append({'message': str(event)})
    
    # Topology events
    topo_events = r.lrange(KEY_TOPO_EVENTS, 0, 4)
    for event in topo_events:
        try:
            state['topo_events'].append(json.loads(event))
        except:
            pass
    
    return state


# ==============================================================================
# STATE DISPLAY
# ==============================================================================

def print_state(state):
    """Pretty print the state."""
    print("=" * 70)
    print("  SDN DISTRIBUTED CONTROLLER - REDIS STATE MONITOR v2.0")
    print("  Time:", time.strftime("%Y-%m-%d %H:%M:%S"))
    print("=" * 70)
    
    # -------------------------------------------------------------------------
    # Master Status
    # -------------------------------------------------------------------------
    print("\n👑 MASTER STATUS")
    print("-" * 50)
    
    master = state['master']
    if master.get('id'):
        heartbeat = master.get('heartbeat')
        hb_age = time.time() - float(heartbeat) if heartbeat else 999
        
        if hb_age < HEARTBEAT_TIMEOUT:
            status = "✓ ALIVE"
            status_color = ""
        else:
            status = "✗ DEAD (heartbeat timeout)"
            status_color = ""
        
        print(f"  Master ID    : {master['id']}")
        print(f"  Priority     : {master.get('priority', '?')}")
        print(f"  Heartbeat    : {format_time_ago(heartbeat)} {status}")
        print(f"  Generation ID: {master.get('generation_id', '?')}")
    else:
        print("  (no master registered)")
    
    # -------------------------------------------------------------------------
    # Controllers
    # -------------------------------------------------------------------------
    print("\n📡 CONTROLLERS")
    print("-" * 50)
    
    if state['controllers']:
        # Sort by priority (highest first)
        sorted_ctrls = sorted(
            state['controllers'].items(),
            key=lambda x: x[1].get('priority', 0) if isinstance(x[1], dict) else 0,
            reverse=True
        )
        
        for ctrl_id, info in sorted_ctrls:
            if isinstance(info, dict):
                role = info.get('role', 'unknown')
                priority = info.get('priority', '?')
                last_seen = info.get('last_seen', 0)
                switches = info.get('switches', [])
                stats = info.get('stats', {})
                topo_info = info.get('topology', {})
                
                # Determine status
                age = time.time() - last_seen if last_seen else 999
                if age < 5:
                    status = "active"
                else:
                    status = f"stale ({age:.0f}s)"
                
                # Icon based on role
                if role == "MASTER":
                    icon = "👑"
                elif role == "ACTING-MASTER":
                    icon = "⚡"
                else:
                    icon = "🔹"
                
                print(f"  {icon} {ctrl_id}")
                print(f"      Role: {role} | Priority: {priority} | Status: {status}")
                print(f"      Switches: {switches if switches else '(none)'}")
                
                if stats:
                    pkts = stats.get('packets_in', 0)
                    flows = stats.get('flows_installed', 0)
                    failovers = stats.get('failovers', 0)
                    print(f"      Stats: packets={pkts}, flows={flows}, failovers={failovers}")
                
                if topo_info:
                    links_up = topo_info.get('links_up', 0)
                    print(f"      Topology: {links_up} links UP")
            else:
                print(f"  ? {ctrl_id}: {info}")
    else:
        print("  (no controllers registered)")
    
    # -------------------------------------------------------------------------
    # Topology (LLDP)
    # -------------------------------------------------------------------------
    print("\n🗺️  TOPOLOGY (LLDP Discovery)")
    print("-" * 50)
    
    links = state['topology']['links']
    if links:
        up_links = [l for l in links if l.get('state') == 'UP']
        down_links = [l for l in links if l.get('state') != 'UP']
        
        for link in up_links:
            src = f"s{link['src_dpid']}:p{link['src_port']}"
            dst = f"s{link['dst_dpid']}:p{link['dst_port']}"
            last_seen = format_time_ago(link.get('last_seen'))
            print(f"  ✓ {src} <--> {dst}  (seen: {last_seen})")
        
        for link in down_links:
            src = f"s{link['src_dpid']}:p{link['src_port']}"
            dst = f"s{link['dst_dpid']}:p{link['dst_port']}"
            print(f"  ✗ {src} <--> {dst}  [DOWN]")
        
        print(f"\n  Summary: {len(up_links)} UP, {len(down_links)} DOWN")
    else:
        print("  (no links discovered yet)")
        print("  → Links appear after LLDP packets are exchanged")
    
    # Graph adjacency
    graph = state['topology']['graph']
    if graph:
        print(f"\n  Graph nodes: {list(graph.keys())}")
        # Show adjacencies
        for node, neighbors in graph.items():
            neighbor_list = list(neighbors.keys())
            print(f"    s{node} → {['s'+n for n in neighbor_list]}")
    
    # -------------------------------------------------------------------------
    # MAC Tables
    # -------------------------------------------------------------------------
    print("\n🔗 MAC ADDRESS TABLES")
    print("-" * 50)
    
    if state['mac_tables']:
        for dpid, macs in sorted(state['mac_tables'].items()):
            print(f"  Switch dpid={dpid}: {len(macs)} entries")
            if macs:
                # Show first 5 entries
                for i, (mac, port) in enumerate(macs.items()):
                    if i >= 5:
                        print(f"    ... and {len(macs) - 5} more")
                        break
                    print(f"    {mac} → port {port}")
            else:
                print("    (empty)")
    else:
        print("  (no MAC entries learned)")
        print("  → MACs appear after hosts communicate (ping)")
    
    # -------------------------------------------------------------------------
    # Events
    # -------------------------------------------------------------------------
    print("\n📋 RECENT EVENTS")
    print("-" * 50)
    
    if state['events']:
        for event in state['events'][:8]:
            ctrl = event.get('controller', '?')
            role = event.get('role', '')
            msg = event.get('message', str(event))
            level = event.get('level', 'INFO')
            
            # Icon based on level
            if level == 'ERROR':
                icon = "❌"
            elif level == 'WARN':
                icon = "⚠️"
            else:
                icon = "•"
            
            role_str = f"|{role}" if role else ""
            print(f"  {icon} [{ctrl}{role_str}] {msg}")
    else:
        print("  (no events)")
    
    # Topology events
    if state['topo_events']:
        print("\n🌐 TOPOLOGY EVENTS")
        print("-" * 50)
        for event in state['topo_events'][:5]:
            msg = event.get('message', '')
            print(f"  • {msg}")
    
    print("\n" + "=" * 70)


# ==============================================================================
# CLEAR STATE
# ==============================================================================

def clear_all_state(r):
    """Clear all SDN-related keys from Redis."""
    print("Clearing all SDN state from Redis...")
    print("-" * 40)
    
    count = 0
    
    # Find and delete all sdn:* keys
    for key in r.keys("sdn:*"):
        r.delete(key)
        print(f"  Deleted: {key}")
        count += 1
    
    if count == 0:
        print("  (no keys found)")
    else:
        print("-" * 40)
        print(f"Deleted {count} keys. Done!")


# ==============================================================================
# MAIN
# ==============================================================================

def main():
    r = redis.Redis(
        host=REDIS_HOST,
        port=REDIS_PORT,
        db=REDIS_DB,
        decode_responses=True
    )
    
    # Check connection
    try:
        r.ping()
    except redis.ConnectionError:
        print("=" * 50)
        print("ERROR: Cannot connect to Redis!")
        print("=" * 50)
        print(f"\nRedis host: {REDIS_HOST}:{REDIS_PORT}")
        print("\nTo start Redis:")
        print("  sudo systemctl start redis-server")
        print("  # or")
        print("  redis-server")
        print("")
        sys.exit(1)
    
    # Parse arguments
    if len(sys.argv) > 1:
        arg = sys.argv[1].lower()
        
        if arg in ['--watch', '-w', 'watch']:
            # Continuous monitoring
            print("Watching Redis state (Ctrl+C to stop)...\n")
            try:
                while True:
                    clear_screen()
                    state = get_state(r)
                    print_state(state)
                    print("\n[Refreshing every 2 seconds... Press Ctrl+C to stop]")
                    time.sleep(2)
            except KeyboardInterrupt:
                print("\nStopped.")
        
        elif arg in ['--clear', '-c', 'clear']:
            confirm = input("This will delete ALL SDN state. Continue? [y/N] ")
            if confirm.lower() == 'y':
                clear_all_state(r)
            else:
                print("Cancelled.")
        
        elif arg in ['--help', '-h', 'help']:
            print_help()
        
        else:
            print(f"Unknown argument: {arg}")
            print_help()
            sys.exit(1)
    else:
        # One-time view
        state = get_state(r)
        print_state(state)
        print("\nTip: Use --watch for continuous monitoring")


def print_help():
    """Print usage help."""
    print("""
SDN Redis State Monitor v2.0
============================

Usage:
  python3 redis_monitor.py           # View state once
  python3 redis_monitor.py --watch   # Continuous monitoring (2s refresh)
  python3 redis_monitor.py --clear   # Clear all SDN state
  python3 redis_monitor.py --help    # Show this help

What it monitors:
  • Master controller status and heartbeat
  • All registered controllers (role, priority, status)
  • LLDP topology (discovered links between switches)
  • MAC address tables per switch
  • Controller events and topology events

Requirements:
  • Redis server running on localhost:6379
  • pip install redis
""")


if __name__ == '__main__':
    main()

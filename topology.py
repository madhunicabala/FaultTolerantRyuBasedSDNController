#!/usr/bin/env python3
"""
================================================================================
MULTI-CONTROLLER TRIANGLE TOPOLOGY FOR SDN FAULT TOLERANCE + LLDP DEMO
================================================================================

Compatible with: Python 3.12 / Ubuntu 24.04 / Mininet 2.3.0

This topology is designed to demonstrate:
- LLDP-based topology discovery (links between switches)
- Fault-tolerant controller failover
- Link failure detection
- Shortest path computation

TOPOLOGIES AVAILABLE:
---------------------

1. SIMPLE (1 switch, 4 hosts) - Basic failover testing
   
        h1    h2    h3    h4
         \    |     |    /
          +---+--+--+---+
               [s1]

2. TRIANGLE (3 switches, 6 hosts) - LLDP topology discovery
   
             h1  h2
              \  /
              [s1]
              /  \
             /    \
           [s2]--[s3]
           /  \  /  \
          h3  h4 h5  h6

3. LINEAR (3 switches, 6 hosts) - Path computation testing
   
        h1  h2      h3  h4      h5  h6
         \  /        \  /        \  /
         [s1]-------[s2]-------[s3]

4. MESH (4 switches, 8 hosts) - Complex topology
   
         [s1]------[s2]
          | \    / |
          |  \  /  |
          |   \/   |
          |   /\   |
          |  /  \  |
          | /    \ |
         [s3]------[s4]

USAGE:
------
    # Start with triangle topology (recommended for LLDP demo)
    sudo python3 topology.py --topo triangle
    
    # Start with simple topology (basic testing)
    sudo python3 topology.py --topo simple
    
    # Start with linear topology
    sudo python3 topology.py --topo linear
    
    # Use with custom Mininet command
    sudo mn --custom topology.py --topo triangle --controller=none --switch=ovsk

Author: CMPE210 SDN Project Team
================================================================================
"""

from mininet.topo import Topo
from mininet.net import Mininet
from mininet.node import OVSSwitch, RemoteController
from mininet.cli import CLI
from mininet.log import setLogLevel, info
import argparse
import subprocess
import time


# ==============================================================================
# TOPOLOGY CLASSES
# ==============================================================================

class SimpleTopo(Topo):
    """
    Simple single-switch topology for basic testing.
    
        h1    h2    h3    h4
         \    |     |    /
          +---+--+--+---+
               [s1]
    """
    
    def build(self):
        info("*** Building SIMPLE topology (1 switch, 4 hosts)\n")
        
        # Add switch
        s1 = self.addSwitch('s1', protocols='OpenFlow13')
        
        # Add hosts
        for i in range(1, 5):
            host = self.addHost(f'h{i}', ip=f'10.0.0.{i}/24')
            self.addLink(host, s1)


class TriangleTopo(Topo):
    """
    Triangle topology - IDEAL FOR LLDP DISCOVERY DEMO!
    
    3 switches in triangle formation = 3 inter-switch links for LLDP to discover
    
             h1  h2
              \  /
              [s1]
              /  \
             /    \
           [s2]--[s3]
           /  \  /  \
          h3  h4 h5  h6
    
    Links:
        s1 -- s2 (port 3 -- port 3)
        s1 -- s3 (port 4 -- port 3)
        s2 -- s3 (port 4 -- port 4)
    """
    
    def build(self):
        info("*** Building TRIANGLE topology (3 switches, 6 hosts)\n")
        
        # Add switches
        s1 = self.addSwitch('s1', protocols='OpenFlow13', dpid='0000000000000001')
        s2 = self.addSwitch('s2', protocols='OpenFlow13', dpid='0000000000000002')
        s3 = self.addSwitch('s3', protocols='OpenFlow13', dpid='0000000000000003')
        
        # Add hosts for s1 (10.0.1.x subnet)
        h1 = self.addHost('h1', ip='10.0.1.1/24', defaultRoute='via 10.0.1.254')
        h2 = self.addHost('h2', ip='10.0.1.2/24', defaultRoute='via 10.0.1.254')
        
        # Add hosts for s2 (10.0.2.x subnet)
        h3 = self.addHost('h3', ip='10.0.2.1/24', defaultRoute='via 10.0.2.254')
        h4 = self.addHost('h4', ip='10.0.2.2/24', defaultRoute='via 10.0.2.254')
        
        # Add hosts for s3 (10.0.3.x subnet)
        h5 = self.addHost('h5', ip='10.0.3.1/24', defaultRoute='via 10.0.3.254')
        h6 = self.addHost('h6', ip='10.0.3.2/24', defaultRoute='via 10.0.3.254')
        
        # Connect hosts to switches
        # s1: ports 1,2 = hosts, ports 3,4 = switch links
        self.addLink(h1, s1)  # s1-eth1
        self.addLink(h2, s1)  # s1-eth2
        
        # s2: ports 1,2 = hosts, ports 3,4 = switch links
        self.addLink(h3, s2)  # s2-eth1
        self.addLink(h4, s2)  # s2-eth2
        
        # s3: ports 1,2 = hosts, ports 3,4 = switch links
        self.addLink(h5, s3)  # s3-eth1
        self.addLink(h6, s3)  # s3-eth2
        
        # Connect switches in triangle
        # These are the links LLDP will discover!
        self.addLink(s1, s2)  # s1-eth3 <-> s2-eth3
        self.addLink(s1, s3)  # s1-eth4 <-> s3-eth3
        self.addLink(s2, s3)  # s2-eth4 <-> s3-eth4
        
        info("*** Triangle links created:\n")
        info("    s1:port3 <-> s2:port3\n")
        info("    s1:port4 <-> s3:port3\n")
        info("    s2:port4 <-> s3:port4\n")


class TriangleTopoFlat(Topo):
    """
    Triangle topology with FLAT addressing (all hosts same subnet).
    Simpler for L2 learning switch testing.
    
             h1  h2
              \  /
              [s1]
              /  \
             /    \
           [s2]--[s3]
           /  \  /  \
          h3  h4 h5  h6
    
    All hosts: 10.0.0.x/24
    """
    
    def build(self):
        info("*** Building TRIANGLE-FLAT topology (3 switches, 6 hosts, flat L2)\n")
        
        # Add switches
        s1 = self.addSwitch('s1', protocols='OpenFlow13', dpid='0000000000000001')
        s2 = self.addSwitch('s2', protocols='OpenFlow13', dpid='0000000000000002')
        s3 = self.addSwitch('s3', protocols='OpenFlow13', dpid='0000000000000003')
        
        # Add hosts (all same subnet for L2 switching)
        h1 = self.addHost('h1', ip='10.0.0.1/24')
        h2 = self.addHost('h2', ip='10.0.0.2/24')
        h3 = self.addHost('h3', ip='10.0.0.3/24')
        h4 = self.addHost('h4', ip='10.0.0.4/24')
        h5 = self.addHost('h5', ip='10.0.0.5/24')
        h6 = self.addHost('h6', ip='10.0.0.6/24')
        
        # Connect hosts to switches
        self.addLink(h1, s1)
        self.addLink(h2, s1)
        self.addLink(h3, s2)
        self.addLink(h4, s2)
        self.addLink(h5, s3)
        self.addLink(h6, s3)
        
        # Connect switches in triangle
        self.addLink(s1, s2)
        self.addLink(s1, s3)
        self.addLink(s2, s3)


class LinearTopo(Topo):
    """
    Linear topology for path computation testing.
    
        h1  h2      h3  h4      h5  h6
         \  /        \  /        \  /
         [s1]-------[s2]-------[s3]
    """
    
    def build(self):
        info("*** Building LINEAR topology (3 switches, 6 hosts)\n")
        
        s1 = self.addSwitch('s1', protocols='OpenFlow13', dpid='0000000000000001')
        s2 = self.addSwitch('s2', protocols='OpenFlow13', dpid='0000000000000002')
        s3 = self.addSwitch('s3', protocols='OpenFlow13', dpid='0000000000000003')
        
        # Hosts
        for i, switch in enumerate([s1, s1, s2, s2, s3, s3], 1):
            host = self.addHost(f'h{i}', ip=f'10.0.0.{i}/24')
            self.addLink(host, switch)
        
        # Linear switch connections
        self.addLink(s1, s2)
        self.addLink(s2, s3)


class MeshTopo(Topo):
    """
    Full mesh topology for complex testing.
    
         [s1]------[s2]
          | \    / |
          |  \  /  |
          |   \/   |
          |   /\   |
          |  /  \  |
          | /    \ |
         [s3]------[s4]
    """
    
    def build(self):
        info("*** Building MESH topology (4 switches, 8 hosts)\n")
        
        switches = []
        for i in range(1, 5):
            s = self.addSwitch(f's{i}', protocols='OpenFlow13', 
                              dpid=f'000000000000000{i}')
            switches.append(s)
        
        # Add 2 hosts per switch
        for i, s in enumerate(switches, 1):
            h1 = self.addHost(f'h{(i-1)*2+1}', ip=f'10.0.0.{(i-1)*2+1}/24')
            h2 = self.addHost(f'h{(i-1)*2+2}', ip=f'10.0.0.{(i-1)*2+2}/24')
            self.addLink(h1, s)
            self.addLink(h2, s)
        
        # Full mesh connections
        for i in range(len(switches)):
            for j in range(i + 1, len(switches)):
                self.addLink(switches[i], switches[j])


# ==============================================================================
# TOPOLOGY DICTIONARY (for --custom flag)
# ==============================================================================

topos = {
    'simple': SimpleTopo,
    'triangle': TriangleTopo,
    'triangleflat': TriangleTopoFlat,
    'linear': LinearTopo,
    'mesh': MeshTopo,
    # Aliases
    'multictopo': SimpleTopo,
    'tri': TriangleTopo,
}


# ==============================================================================
# HELPER FUNCTIONS
# ==============================================================================

def add_controllers_to_switch(switch_name: str, controllers: list):
    """Add multiple controllers to a switch using ovs-vsctl."""
    # Remove existing controllers
    subprocess.run(['ovs-vsctl', 'del-controller', switch_name], 
                   capture_output=True)
    
    # Add new controllers
    ctrl_strs = [f'tcp:{ip}:{port}' for ip, port in controllers]
    cmd = ['ovs-vsctl', 'set-controller', switch_name] + ctrl_strs
    subprocess.run(cmd, check=True)
    info(f"*** {switch_name}: controllers set to {ctrl_strs}\n")


def configure_multi_controller(net, controllers: list):
    """Configure all switches with multiple controllers."""
    info("\n*** Configuring multi-controller setup\n")
    
    for switch in net.switches:
        add_controllers_to_switch(switch.name, controllers)
    
    # Set fail mode to secure (important for proper failover)
    for switch in net.switches:
        subprocess.run(['ovs-vsctl', 'set-fail-mode', switch.name, 'secure'],
                      capture_output=True)
        info(f"*** {switch.name}: fail-mode set to secure\n")


def print_topology_info(net):
    """Print topology information."""
    info("\n" + "=" * 60 + "\n")
    info("  TOPOLOGY INFORMATION\n")
    info("=" * 60 + "\n")
    
    info("\nSWITCHES:\n")
    for s in net.switches:
        dpid = s.dpid if hasattr(s, 'dpid') else 'N/A'
        info(f"  {s.name} (dpid={dpid})\n")
        for intf in s.intfList():
            if intf.link:
                peer = intf.link.intf1 if intf.link.intf2 == intf else intf.link.intf2
                info(f"    {intf.name} <-> {peer.name}\n")
    
    info("\nHOSTS:\n")
    for h in net.hosts:
        info(f"  {h.name}: {h.IP()}\n")
    
    info("\nLINKS (for LLDP discovery):\n")
    switch_links = []
    for link in net.links:
        if 's' in link.intf1.node.name and 's' in link.intf2.node.name:
            switch_links.append(link)
            info(f"  {link.intf1.node.name}:{link.intf1.name} <-> {link.intf2.node.name}:{link.intf2.name}\n")
    
    info(f"\nTotal switch-to-switch links: {len(switch_links)}\n")
    info("=" * 60 + "\n")


def print_test_commands():
    """Print helpful test commands."""
    info("\n" + "=" * 60 + "\n")
    info("  USEFUL TEST COMMANDS\n")
    info("=" * 60 + "\n")
    info("""
  CONNECTIVITY:
    pingall                    - Test all host connectivity
    h1 ping h6                 - Ping between specific hosts
    
  LINK FAILURE (LLDP test):
    link s1 s2 down            - Bring down link between s1 and s2
    link s1 s2 up              - Bring link back up
    
  TRAFFIC GENERATION:
    h1 iperf -s &              - Start iperf server on h1
    h2 iperf -c 10.0.0.1 -t 60 - Run 60s iperf test
    
  MONITORING:
    sh ovs-ofctl dump-flows s1 - Show flows on s1
    sh ovs-vsctl show          - Show OVS config
    
  EXIT:
    exit                       - Clean exit
""")
    info("=" * 60 + "\n")


# ==============================================================================
# MAIN RUNNER
# ==============================================================================

def run_topology(topo_name: str, controllers: list = None):
    """Run the specified topology with optional multi-controller setup."""
    
    setLogLevel('info')
    
    # Default controllers
    if controllers is None:
        controllers = [
            ('127.0.0.1', 6633),
            ('127.0.0.1', 6634),
        ]
    
    # Get topology class
    if topo_name not in topos:
        info(f"Unknown topology: {topo_name}\n")
        info(f"Available: {list(topos.keys())}\n")
        return
    
    topo = topos[topo_name]()
    
    info("\n" + "=" * 60 + "\n")
    info(f"  STARTING {topo_name.upper()} TOPOLOGY\n")
    info("=" * 60 + "\n")
    
    # Create network without controller (we'll add them manually)
    net = Mininet(
        topo=topo,
        switch=OVSSwitch,
        controller=None,
        autoSetMacs=True,
        autoStaticArp=True,
    )
    
    # Start network
    net.start()
    
    # Configure multi-controller
    configure_multi_controller(net, controllers)
    
    # Print info
    print_topology_info(net)
    print_test_commands()
    
    info("\n*** Network ready! Starting CLI...\n")
    info("*** Make sure your controllers are running!\n\n")
    
    # Start CLI
    CLI(net)
    
    # Cleanup
    info("\n*** Stopping network\n")
    net.stop()


# ==============================================================================
# ENTRY POINT
# ==============================================================================

if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description='Multi-Controller SDN Topology for Fault Tolerance Demo',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  sudo python3 topology.py --topo triangle
  sudo python3 topology.py --topo simple --ctrl1 6633 --ctrl2 6634
  sudo python3 topology.py --topo mesh --ctrl1 6633 --ctrl2 6634 --ctrl3 6635
        """
    )
    
    parser.add_argument('--topo', '-t', 
                        default='triangle',
                        choices=['simple', 'triangle', 'triangleflat', 'linear', 'mesh'],
                        help='Topology type (default: triangle)')
    
    parser.add_argument('--ctrl1', type=int, default=6633,
                        help='Port for controller 1 (default: 6633)')
    
    parser.add_argument('--ctrl2', type=int, default=6634,
                        help='Port for controller 2 (default: 6634)')
    
    parser.add_argument('--ctrl3', type=int, default=None,
                        help='Port for controller 3 (optional)')
    
    parser.add_argument('--host', default='127.0.0.1',
                        help='Controller host IP (default: 127.0.0.1)')
    
    args = parser.parse_args()
    
    # Build controller list
    controllers = [
        (args.host, args.ctrl1),
        (args.host, args.ctrl2),
    ]
    if args.ctrl3:
        controllers.append((args.host, args.ctrl3))
    
    run_topology(args.topo, controllers)

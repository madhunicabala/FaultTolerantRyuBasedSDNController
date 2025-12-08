#!/usr/bin/env python3
"""
Multi-Controller SDN Demo
Compatible with Ubuntu 24.04 / Python 3.12 / Mininet 2.3.0
"""

import sys
import os

# --- Add project root and topo directory to Python path ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOPO_DIR = os.path.join(BASE_DIR, 'topo')

if BASE_DIR not in sys.path:
    sys.path.append(BASE_DIR)

if TOPO_DIR not in sys.path:
    sys.path.append(TOPO_DIR)

from mininet.net import Mininet
from mininet.node import OVSKernelSwitch
from mininet.cli import CLI
from mininet.log import setLogLevel, info

# Import topology - handles both direct run and module import
try:
    from topo.multi_controller_topo import MultiControllerTopo
except ImportError:
    from multi_controller_topo import MultiControllerTopo


def run_multi_controller_demo():
    """
    Automates:
    - Building the 1-switch, 4-host topology
    - Starting Mininet with no built-in controller
    - Wiring s1 to three external Ryu controllers (6633, 6634, 6635)
    - Setting OpenFlow13 & fail_mode=secure
    - Running an initial pingAll
    - Dropping into Mininet CLI for live demo
    """
    setLogLevel('info')

    info('*** Creating network with MultiControllerTopo\n')
    topo = MultiControllerTopo()
    net = Mininet(
        topo=topo,
        switch=OVSKernelSwitch,
        controller=None,   # We'll attach external controllers
        autoSetMacs=True
    )

    net.start()
    info('*** Network started\n')

    s1 = net.get('s1')
    s2 = net.get('s2')
    
    info('*** Attaching s1 to external controllers on ports 6633 and 6634\n')
    s1.cmd('ovs-vsctl set-controller s1 tcp:127.0.0.1:6633 tcp:127.0.0.1:6634 tcp:127.0.0.1:6635')
	
    for sw in (s1, s2):
        sw.cmd('ovs-vsctl set-controller {} tcp:127.0.0.1:6633 tcp:127.0.0.1:6634 tcp:127.0.0.1:6635'
           .format(sw.name))
        sw.cmd('ovs-vsctl set bridge {} protocols=OpenFlow13'.format(sw.name))
        sw.cmd('ovs-vsctl set-fail-mode {} secure'.format(sw.name))

    info('*** Setting OpenFlow13 and fail_mode=secure\n')
    s1.cmd('ovs-vsctl set bridge s1 protocols=OpenFlow13')
    s1.cmd('ovs-vsctl set-fail-mode s1 secure')

    info('*** Current OVS state:\n')
    print(s1.cmd('ovs-vsctl show'))

    info('*** Controller status:\n')
    print(s1.cmd('ovs-vsctl get-controller s1'))

    info('*** Warming up: running pingAll once\n')
    net.pingAll()

    info('\n')
    info('*** ================================================\n')
    info('***   MULTI-CONTROLLER SDN DEMO READY\n')
    info('*** ================================================\n')
    info('\n')
    info('*** Useful commands:\n')
    info('    h1 ping -c 5 h4                           # Basic ping\n')
    info('    h1 ping -i 0.2 h4                         # Fast ping for failover test\n')
    info('    sh ovs-ofctl -O OpenFlow13 dump-flows s1  # View flow table\n')
    info('    sh ovs-vsctl show                         # View OVS config\n')
    info('    sh ovs-vsctl list controller              # Controller status\n')
    info('\n')
    info('*** Failover test steps:\n')
    info('    1. Run: h1 ping -i 0.2 h4\n')
    info('    2. In another terminal, kill controller on port 6633\n')
    info('    3. Watch ping - brief loss then recovery via port 6634\n')
    info('\n')

    CLI(net)
    net.stop()
    info('*** Network stopped\n')


if __name__ == '__main__':
    run_multi_controller_demo()

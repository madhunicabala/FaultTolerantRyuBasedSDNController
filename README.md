# Fault-Tolerant Distributed SDN Controller System

A resilient Software-Defined Networking (SDN) control plane implementation featuring automatic failover with near-zero packet loss. Built for CMPE 210 at San Jose State University.

## Overview

This project implements a **warm standby multi-controller architecture** for SDN networks. A designated master controller (priority 100) actively processes packets while slave controllers monitor system health via Redis heartbeat. When the master fails, a slave automatically promotes itself to master, ensuring network continuity.

### Key Features

- **Automatic Failover**: Seamless master-to-slave promotion with near-zero packet loss
- **State Synchronization**: Shared MAC table via Redis ensures consistent forwarding decisions
- **LLDP Topology Discovery**: Automatic link detection between switches
- **Graceful Handover**: When the original master returns, proper role transition occurs
- **OpenFlow 1.3 Compliance**: Full role-based control with generation ID management

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                      Control Plane                          │
│  ┌─────────────┐         ┌─────────────┐                   │
│  │   Master    │◄───────►│    Redis    │◄───────►│  Slave  │
│  │ Controller  │         │   Server    │         │Controller│
│  │ (Priority   │         │             │         │(Priority │
│  │    100)     │         │ - Heartbeat │         │   50)    │
│  └──────┬──────┘         │ - MAC Table │         └────┬─────┘
│         │                │ - Topology  │              │       │
└─────────┼────────────────┴─────────────┴──────────────┼──────┘
          │                                             │
          │              OpenFlow 1.3                   │
          ▼                                             ▼
┌─────────────────────────────────────────────────────────────┐
│                       Data Plane                            │
│    ┌────────┐        ┌────────┐        ┌────────┐          │
│    │   S1   │────────│   S2   │────────│   S3   │          │
│    └────┬───┘        └────┬───┘        └────┬───┘          │
│         │                 │                 │               │
│        H1                H2                H3               │
└─────────────────────────────────────────────────────────────┘
```

## Prerequisites

- **Ubuntu 24.04** (tested on ARM via VMware Fusion)
- **Python 3.12+**
- **Mininet 2.3.0**
- **Open vSwitch**
- **Redis Server**
- **Ryu SDN Framework**

## Installation

### 1. Install Dependencies

```bash
# Update system
sudo apt update && sudo apt upgrade -y

# Install Mininet
sudo apt install mininet -y

# Install Open vSwitch
sudo apt install openvswitch-switch -y

# Install Redis
sudo apt install redis-server -y
sudo systemctl enable redis-server
sudo systemctl start redis-server

# Install Python dependencies
pip install ryu redis
```

### 2. Clone Repository

```bash
git clone https://github.com/yourusername/sdn-fault-tolerant.git
cd sdn-fault-tolerant
```

## Project Structure

```
sdn-fault-tolerant/
├── controllers/
│   ├── master_controller.py      # Master controller implementation
│   └── slave_controller.py       # Slave controller implementation
├── topologies/
│   ├── simple_topo.py            # Basic 2-switch topology
│   ├── linear_topo.py            # Linear multi-switch topology
│   └── mesh_topo.py              # Complex mesh topology
├── utils/
│   ├── redis_monitor.py          # Real-time Redis state monitoring
│   └── demo_script.sh            # Automated demonstration script
├── tests/
│   └── test_failover.py          # Failover test scenarios
├── README.md
└── requirements.txt
```

## Usage

### Quick Start

**Terminal 1 - Start Redis Monitor (optional but recommended):**
```bash
python utils/redis_monitor.py
```

**Terminal 2 - Start Master Controller:**
```bash
ryu-manager controllers/master_controller.py --ofp-tcp-listen-port 6633
```

**Terminal 3 - Start Slave Controller:**
```bash
ryu-manager controllers/slave_controller.py --ofp-tcp-listen-port 6634
```

**Terminal 4 - Start Mininet Topology:**
```bash
sudo python topologies/linear_topo.py
```

### Testing Failover

1. **Verify connectivity:**
   ```bash
   mininet> pingall
   ```

2. **Kill the master controller** (Ctrl+C in Terminal 2)

3. **Observe slave promotion** in Redis monitor

4. **Verify continued connectivity:**
   ```bash
   mininet> pingall
   ```

### Running the Demo Script

```bash
chmod +x utils/demo_script.sh
./utils/demo_script.sh
```

## Redis Keys

| Key | Description |
|-----|-------------|
| `sdn:heartbeat` | Master controller heartbeat timestamp |
| `sdn:master_id` | Current master controller identifier |
| `sdn:mac_table:<dpid>` | MAC address table per switch |
| `sdn:topology:links` | Discovered network links via LLDP |
| `sdn:generation_id` | OpenFlow generation ID for role management |

## Configuration

Key parameters can be adjusted in the controller files:

```python
HEARTBEAT_INTERVAL = 1      # Seconds between heartbeats
HEARTBEAT_TIMEOUT = 3       # Seconds before master considered dead
MASTER_PRIORITY = 100       # OpenFlow role priority for master
SLAVE_PRIORITY = 50         # OpenFlow role priority for slave
HANDOVER_DELAY = 2          # Seconds to wait during graceful handover
```

## Testing Scenarios

1. **Basic Connectivity**: Verify hosts can ping each other
2. **Master Failover**: Kill master, verify slave promotion and continued connectivity
3. **Master Return**: Restart original master, verify graceful handover
4. **MAC Synchronization**: Add new hosts, verify MAC table replication
5. **Topology Discovery**: Check LLDP-discovered links in Redis

## Known Limitations

- Failover time depends on heartbeat timeout configuration
- Brief packet loss (~1-2 seconds) may occur during role transition
- Tested primarily on linear topologies; triangle topologies may cause MAC flapping

## Team

- **Made** 
- **Madhunica Balasubramanian**
- **Harshwardhan Ashish Bhangale**
- **Minny Chau Ho**

## Course

CMPE 210 - Software Defined Networking  
San Jose State University  
Fall 2024

## References

- [Ryu SDN Framework Documentation](https://ryu.readthedocs.io/)
- [OpenFlow 1.3 Specification](https://opennetworking.org/wp-content/uploads/2014/10/openflow-spec-v1.3.0.pdf)
- [Mininet Walkthrough](http://mininet.org/walkthrough/)

## License

This project is for educational purposes as part of CMPE 210 coursework.

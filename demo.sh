#!/bin/bash
#===============================================================================
# SDN FAULT-TOLERANT CONTROLLER + LLDP TOPOLOGY DISCOVERY DEMO
#===============================================================================
#
# This script helps launch the complete demo environment:
# - Redis for shared state
# - Multiple Ryu controllers (1 master, 2 slaves)
# - Mininet with triangle topology
# - Redis state monitor
#
# USAGE:
#   ./demo.sh start      - Start all components
#   ./demo.sh stop       - Stop all components
#   ./demo.sh monitor    - Watch Redis state
#   ./demo.sh clear      - Clear Redis state
#   ./demo.sh test       - Run connectivity tests
#
# REQUIREMENTS:
#   - Redis server
#   - Ryu SDN Framework
#   - Mininet
#   - Python 3.12+
#
# Author: CMPE210 SDN Project Team
#===============================================================================

set -e

# Configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONTROLLER_SCRIPT="ft_distributed_controller_v2.py"

CTRL1_PORT=6633
CTRL2_PORT=6634
CTRL3_PORT=6635

CTRL1_ID="ctrl1"
CTRL2_ID="ctrl2"
CTRL3_ID="ctrl3"

CTRL1_PRIORITY=100  # Master
CTRL2_PRIORITY=50   # Slave (high priority)
CTRL3_PRIORITY=30   # Slave (low priority)

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m' # No Color

#===============================================================================
# Helper Functions
#===============================================================================

print_header() {
    echo ""
    echo -e "${CYAN}================================================================${NC}"
    echo -e "${CYAN}  $1${NC}"
    echo -e "${CYAN}================================================================${NC}"
}

print_step() {
    echo -e "${GREEN}[*]${NC} $1"
}

print_warn() {
    echo -e "${YELLOW}[!]${NC} $1"
}

print_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

check_redis() {
    if ! redis-cli ping > /dev/null 2>&1; then
        print_error "Redis is not running!"
        echo "Start Redis with: sudo systemctl start redis-server"
        exit 1
    fi
    print_step "Redis is running"
}

check_file() {
    if [ ! -f "$SCRIPT_DIR/$1" ]; then
        print_error "File not found: $1"
        echo "Make sure you're in the correct directory"
        exit 1
    fi
}

#===============================================================================
# Start Components
#===============================================================================

start_controller() {
    local id=$1
    local port=$2
    local priority=$3
    local log_file="/tmp/${id}.log"
    
    print_step "Starting $id (priority=$priority, port=$port)..."
    
    CONTROLLER_ID=$id CONTROLLER_PRIORITY=$priority \
        ryu-manager --ofp-tcp-listen-port $port \
        "$SCRIPT_DIR/$CONTROLLER_SCRIPT" \
        > "$log_file" 2>&1 &
    
    echo $! > "/tmp/${id}.pid"
    sleep 1
    
    if ps -p $(cat "/tmp/${id}.pid") > /dev/null 2>&1; then
        print_step "$id started (PID: $(cat /tmp/${id}.pid), log: $log_file)"
    else
        print_error "Failed to start $id. Check $log_file"
        cat "$log_file"
        exit 1
    fi
}

start_mininet() {
    print_step "Starting Mininet with triangle topology..."
    print_warn "This will open in a new terminal window"
    
    # Check if topology.py exists
    if [ -f "$SCRIPT_DIR/topology.py" ]; then
        gnome-terminal --title="Mininet" -- bash -c "
            cd $SCRIPT_DIR
            sudo python3 topology.py --topo triangleflat --ctrl1 $CTRL1_PORT --ctrl2 $CTRL2_PORT --ctrl3 $CTRL3_PORT
        " 2>/dev/null || \
        xterm -title "Mininet" -e "
            cd $SCRIPT_DIR
            sudo python3 topology.py --topo triangleflat --ctrl1 $CTRL1_PORT --ctrl2 $CTRL2_PORT --ctrl3 $CTRL3_PORT
        " 2>/dev/null || \
        print_warn "Could not open new terminal. Run manually:
            sudo python3 $SCRIPT_DIR/topology.py --topo triangleflat"
    else
        # Fallback to simple mn command
        gnome-terminal --title="Mininet" -- bash -c "
            sudo mn --topo=linear,3 --switch=ovsk,protocols=OpenFlow13 \
                --controller=remote,ip=127.0.0.1,port=$CTRL1_PORT \
                --controller=remote,ip=127.0.0.1,port=$CTRL2_PORT
        " 2>/dev/null || \
        print_warn "Run Mininet manually:
            sudo mn --topo=linear,3 --switch=ovsk,protocols=OpenFlow13 --controller=remote,ip=127.0.0.1,port=$CTRL1_PORT"
    fi
}

start_monitor() {
    print_step "Starting Redis state monitor..."
    
    gnome-terminal --title="Redis Monitor" -- bash -c "
        cd $SCRIPT_DIR
        python3 $CONTROLLER_SCRIPT --watch
    " 2>/dev/null || \
    xterm -title "Redis Monitor" -e "
        cd $SCRIPT_DIR
        python3 $CONTROLLER_SCRIPT --watch
    " 2>/dev/null || \
    print_warn "Could not open monitor terminal. Run manually:
        python3 $SCRIPT_DIR/$CONTROLLER_SCRIPT --watch"
}

#===============================================================================
# Stop Components
#===============================================================================

stop_controllers() {
    print_step "Stopping controllers..."
    
    for id in $CTRL1_ID $CTRL2_ID $CTRL3_ID; do
        if [ -f "/tmp/${id}.pid" ]; then
            pid=$(cat "/tmp/${id}.pid")
            if ps -p $pid > /dev/null 2>&1; then
                kill $pid 2>/dev/null || true
                print_step "Stopped $id (PID: $pid)"
            fi
            rm -f "/tmp/${id}.pid"
        fi
    done
    
    # Kill any remaining ryu-manager processes
    pkill -f "ryu-manager.*$CONTROLLER_SCRIPT" 2>/dev/null || true
}

stop_mininet() {
    print_step "Cleaning up Mininet..."
    sudo mn -c 2>/dev/null || true
}

#===============================================================================
# Clear State
#===============================================================================

clear_redis() {
    print_step "Clearing Redis state..."
    redis-cli KEYS "sdn:*" | xargs -r redis-cli DEL
    print_step "Redis state cleared"
}

#===============================================================================
# Main Commands
#===============================================================================

cmd_start() {
    print_header "STARTING SDN FAULT-TOLERANCE DEMO"
    
    check_redis
    check_file "$CONTROLLER_SCRIPT"
    
    # Clear any old state
    clear_redis
    
    # Start controllers
    echo ""
    print_step "Starting controllers..."
    start_controller $CTRL1_ID $CTRL1_PORT $CTRL1_PRIORITY
    sleep 1
    start_controller $CTRL2_ID $CTRL2_PORT $CTRL2_PRIORITY
    sleep 1
    start_controller $CTRL3_ID $CTRL3_PORT $CTRL3_PRIORITY
    sleep 2
    
    # Start monitor
    echo ""
    start_monitor
    sleep 1
    
    # Start Mininet
    echo ""
    start_mininet
    
    print_header "DEMO ENVIRONMENT READY"
    echo ""
    echo -e "${GREEN}Controllers:${NC}"
    echo "  $CTRL1_ID (MASTER) - port $CTRL1_PORT - log: /tmp/${CTRL1_ID}.log"
    echo "  $CTRL2_ID (SLAVE)  - port $CTRL2_PORT - log: /tmp/${CTRL2_ID}.log"
    echo "  $CTRL3_ID (SLAVE)  - port $CTRL3_PORT - log: /tmp/${CTRL3_ID}.log"
    echo ""
    echo -e "${GREEN}Test Failover:${NC}"
    echo "  1. In monitor, watch topology links appear"
    echo "  2. Kill master: kill \$(cat /tmp/${CTRL1_ID}.pid)"
    echo "  3. Watch $CTRL2_ID promote to ACTING-MASTER"
    echo "  4. Test link failure: mininet> link s1 s2 down"
    echo ""
    echo -e "${GREEN}Stop Demo:${NC}"
    echo "  ./demo.sh stop"
    echo ""
}

cmd_stop() {
    print_header "STOPPING SDN DEMO"
    stop_controllers
    stop_mininet
    print_step "Demo stopped"
}

cmd_monitor() {
    check_file "$CONTROLLER_SCRIPT"
    python3 "$SCRIPT_DIR/$CONTROLLER_SCRIPT" --watch
}

cmd_clear() {
    check_redis
    clear_redis
}

cmd_status() {
    print_header "DEMO STATUS"
    
    echo ""
    echo -e "${CYAN}Controllers:${NC}"
    for id in $CTRL1_ID $CTRL2_ID $CTRL3_ID; do
        if [ -f "/tmp/${id}.pid" ]; then
            pid=$(cat "/tmp/${id}.pid")
            if ps -p $pid > /dev/null 2>&1; then
                echo -e "  ${GREEN}✓${NC} $id (PID: $pid)"
            else
                echo -e "  ${RED}✗${NC} $id (dead)"
            fi
        else
            echo -e "  ${YELLOW}?${NC} $id (not started)"
        fi
    done
    
    echo ""
    echo -e "${CYAN}Redis:${NC}"
    if redis-cli ping > /dev/null 2>&1; then
        echo -e "  ${GREEN}✓${NC} Running"
        master=$(redis-cli GET sdn:master:id 2>/dev/null || echo "none")
        echo "  Current master: $master"
        links=$(redis-cli HLEN sdn:topology:links 2>/dev/null || echo "0")
        echo "  Topology links: $links"
    else
        echo -e "  ${RED}✗${NC} Not running"
    fi
    
    echo ""
    echo -e "${CYAN}Mininet:${NC}"
    if pgrep -f "ovs-vswitchd" > /dev/null 2>&1; then
        echo -e "  ${GREEN}✓${NC} OVS running"
        switches=$(sudo ovs-vsctl list-br 2>/dev/null | wc -l)
        echo "  Switches: $switches"
    else
        echo -e "  ${YELLOW}?${NC} OVS not detected"
    fi
}

cmd_test() {
    print_header "RUNNING TESTS"
    
    echo ""
    print_step "Testing controller ports..."
    for port in $CTRL1_PORT $CTRL2_PORT $CTRL3_PORT; do
        if nc -z 127.0.0.1 $port 2>/dev/null; then
            echo -e "  ${GREEN}✓${NC} Port $port is listening"
        else
            echo -e "  ${RED}✗${NC} Port $port is not listening"
        fi
    done
    
    echo ""
    print_step "Redis state summary..."
    python3 "$SCRIPT_DIR/$CONTROLLER_SCRIPT" 2>/dev/null || echo "Could not read Redis state"
}

cmd_logs() {
    local id=${1:-$CTRL1_ID}
    if [ -f "/tmp/${id}.log" ]; then
        tail -f "/tmp/${id}.log"
    else
        print_error "Log file not found: /tmp/${id}.log"
    fi
}

cmd_kill_master() {
    if [ -f "/tmp/${CTRL1_ID}.pid" ]; then
        pid=$(cat "/tmp/${CTRL1_ID}.pid")
        print_step "Killing master controller (PID: $pid)..."
        kill $pid 2>/dev/null || true
        print_step "Master killed - watch failover in monitor!"
    else
        print_error "Master PID file not found"
    fi
}

cmd_help() {
    echo ""
    echo "SDN Fault-Tolerant Controller Demo"
    echo ""
    echo "Usage: $0 <command>"
    echo ""
    echo "Commands:"
    echo "  start       - Start all components (controllers, monitor, mininet)"
    echo "  stop        - Stop all components"
    echo "  status      - Show status of all components"
    echo "  monitor     - Watch Redis state in real-time"
    echo "  clear       - Clear Redis state"
    echo "  test        - Run connectivity tests"
    echo "  logs [id]   - Tail controller logs (default: ctrl1)"
    echo "  kill-master - Kill the master controller (test failover)"
    echo "  help        - Show this help"
    echo ""
    echo "Example workflow:"
    echo "  1. ./demo.sh start"
    echo "  2. In mininet: pingall"
    echo "  3. Watch monitor for topology"
    echo "  4. ./demo.sh kill-master"
    echo "  5. Watch failover happen!"
    echo "  6. ./demo.sh stop"
    echo ""
}

#===============================================================================
# Main
#===============================================================================

case "${1:-help}" in
    start)
        cmd_start
        ;;
    stop)
        cmd_stop
        ;;
    status)
        cmd_status
        ;;
    monitor)
        cmd_monitor
        ;;
    clear)
        cmd_clear
        ;;
    test)
        cmd_test
        ;;
    logs)
        cmd_logs "$2"
        ;;
    kill-master|killmaster)
        cmd_kill_master
        ;;
    help|--help|-h)
        cmd_help
        ;;
    *)
        print_error "Unknown command: $1"
        cmd_help
        exit 1
        ;;
esac

#!/bin/sh
# netmode: switches this guest between IPv4 only (@ipv4@), IPv6 only (@ipv6@)
# and dual stack; @mgmt@ stays up in every mode. Rendered by ./freebsd.nix,
# which fills in the NICs' MACs and the resolvers.
set -u
# Nothing here reads input. Without this, rc scripts and dhclient read what
# follows on the terminal, such as the next pasted command.
exec </dev/null

mgmt_mac=@mgmt_mac@
ipv4_mac=@ipv4_mac@
ipv6_mac=@ipv6_mac@
dns4=@dns4@
dns6=@dns6@

usage() {
	cat <<'USAGE'
Usage: netmode <mode>

  ipv4-only  @ipv4@ up, @ipv6@ down; DNS from @ipv4@ (@dns4@)
  ipv6-only  @ipv6@ up, @ipv4@ down; DNS64 (@dns6@)
  dual       both up; DNS64 (@dns6@)
  status     the mode, links, default routes and resolv.conf
  setup      configure rc.conf for netmode; once, from the first boot

A mode is kept across reboots (rc.conf netmode_mode, dual by default).
@mgmt@ is never touched.
USAGE
}

# The interface with MAC $1: names follow PCI order, not the network.
iface_by_mac() {
	for _if in $(ifconfig -l ether); do
		if [ "$(ifconfig "$_if" ether | awk '$1 == "ether" { print $2 }')" = "$1" ]; then
			echo "$_if"
			return 0
		fi
	done
	echo "netmode: no interface with MAC $1" >&2
	return 1
}

# Atomically, so a resolver never reads a partial file.
write_resolv_conf() {
	_tmp=$(mktemp /etc/.resolv.conf.XXXXXX) || return 1
	printf 'nameserver %s\n' "$1" >"$_tmp" &&
		chmod 644 "$_tmp" &&
		mv -f "$_tmp" /etc/resolv.conf
}

# Routes are read and changed in FIB 0 only: SpoofDPI uses the others.

# The interface of the $1 (inet, inet6) default route; empty if none.
default_route_if() {
	route -n get -"$1" default -fib 0 2>/dev/null | awk '$1 == "interface:" { print $2 }'
}

# Waits up to $3 seconds for the $1 default route to be on interface $2.
wait_default_route() {
	_i=0
	while [ "$_i" -lt "$3" ]; do
		if [ "$(default_route_if "$1")" = "$2" ]; then
			return 0
		fi
		sleep 1
		_i=$((_i + 1))
	done
	echo "netmode: no $1 default route on $2 after ${3}s" >&2
	return 1
}

assert_no_default_route() {
	_routes=$(netstat -rn -F 0 -f "$1" | awk '$1 == "default"')
	if [ -n "$_routes" ]; then
		echo "netmode: unexpected $1 default route:" >&2
		echo "$_routes" >&2
		return 1
	fi
}

# Deletes what is left of the $1 default route once its link is down; the
# mode's final check tells whether it stays away.
delete_default_route() {
	if [ -n "$(default_route_if "$1")" ]; then
		route -nq delete -"$1" default -fib 0
	fi
}

ipv4_up() {
	service netif start "$ipv4_if" >/dev/null || return 1
	# devd usually starts dhclient on link up; this covers a missed event.
	# The default route check below tells whether it worked.
	service dhclient quietstart "$ipv4_if" >/dev/null 2>&1 || :
}

ipv4_down() {
	# dhclient leaves no pid file where netif looks: it warns, but dhclient
	# exits by itself once the link is down.
	service netif stop "$ipv4_if" 2>&1 >/dev/null | grep -v '^dhclient not running?' >&2
	delete_default_route inet
}

# netif sends a router solicitation itself (rtsol), rtsold keeps at it.
ipv6_up() {
	service netif start "$ipv6_if" >/dev/null
}

# The kernel keeps a router learned from RAs past the link going down and
# would put its route back: flush the default router list first.
ipv6_down() {
	service netif stop "$ipv6_if" >/dev/null &&
		ndp -R &&
		delete_default_route inet6
}

# Network $1's interface $2: its flags and addresses.
link_status() {
	echo "$1: $(ifconfig "$2" | head -n 1)"
	ifconfig "$2" | awk '$1 == "inet" || $1 == "inet6" { print " " $0 }'
}

status() {
	echo "mode: $(sysrc -n netmode_mode 2>/dev/null || echo "unset (dual at boot)")"
	echo
	link_status @ipv4@ "$ipv4_if"
	link_status @ipv6@ "$ipv6_if"
	echo
	echo "IPv4 default routes:"
	netstat -rn -F 0 -f inet | awk '$1 == "default"'
	echo "IPv6 default routes:"
	netstat -rn -F 0 -f inet6 | awk '$1 == "default"'
	echo
	echo "/etc/resolv.conf:"
	cat /etc/resolv.conf 2>/dev/null || echo "(none)"
}

# rc.conf for netmode, on top of what the seed's network-config wrote to
# /etc/rc.conf.d/network (@mgmt@'s fixed address, DHCP on @ipv4@). The
# image's ifconfig_DEFAULT would run DHCP on @ipv6@ and accept RAs on every
# NIC.
setup() {
	# Stopped under the old config, so its DHCP client stops too.
	service netif stop "$ipv6_if" >/dev/null || return 1
	if sysrc -n ifconfig_DEFAULT >/dev/null 2>&1; then
		sysrc -x ifconfig_DEFAULT || return 1
	fi
	sysrc \
		"ifconfig_${mgmt_if}_ipv6=inet6 ifdisabled" \
		"ifconfig_${ipv4_if}_ipv6=inet6 ifdisabled" \
		"ifconfig_${ipv6_if}=up" \
		"ifconfig_${ipv6_if}_ipv6=inet6 accept_rtadv" \
		rtsold_enable=YES \
		netmode_enable=YES || return 1
	# Applied now too, without restarting @mgmt@ or @ipv4@.
	for _if in "$mgmt_if" "$ipv4_if"; do
		ifconfig "$_if" inet6 -accept_rtadv ifdisabled || return 1
	done
	if ! service rtsold status >/dev/null 2>&1; then
		service rtsold start >/dev/null || return 1
	fi
	echo "netmode: set up; 'service netmode start' applies the mode"
}

mode=${1:-}
case $mode in
ipv4-only | ipv6-only | dual | setup) ;;
status) ;;
"" | -h | --help | help)
	usage
	exit
	;;
*)
	usage >&2
	exit 2
	;;
esac

mgmt_if=$(iface_by_mac "$mgmt_mac") || exit 1
ipv4_if=$(iface_by_mac "$ipv4_mac") || exit 1
ipv6_if=$(iface_by_mac "$ipv6_mac") || exit 1

if [ "$mode" = status ]; then
	status
	exit
fi

if [ "$(id -u)" -ne 0 ]; then
	echo "netmode: run as root" >&2
	exit 1
fi

if [ "$mode" = setup ]; then
	setup || exit 1
	exit
fi

# The new link comes up before the old one goes down.
case $mode in
ipv4-only)
	ipv4_up && ipv6_down && write_resolv_conf "$dns4"
	;;
ipv6-only)
	ipv6_up && ipv4_down && write_resolv_conf "$dns6"
	;;
dual)
	ipv4_up && ipv6_up && write_resolv_conf "$dns6"
	;;
esac || {
	echo "netmode: failed to switch to $mode" >&2
	exit 1
}

# Kept even if the routes below fail to show: the IPv6 router may still be
# booting.
sysrc netmode_mode="$mode" >/dev/null || exit 1

# IPv6 waits longer: its route comes from an RA.
case $mode in
ipv4-only)
	wait_default_route inet "$ipv4_if" 30 &&
		assert_no_default_route inet6
	;;
ipv6-only)
	wait_default_route inet6 "$ipv6_if" 120 &&
		assert_no_default_route inet
	;;
dual)
	wait_default_route inet "$ipv4_if" 30 &&
		wait_default_route inet6 "$ipv6_if" 120
	;;
esac || exit 1
echo "netmode: $mode"

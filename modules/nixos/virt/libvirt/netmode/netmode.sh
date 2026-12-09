#!/bin/sh
# netmode: switches this guest between IPv4 only (@ipv4@), IPv6 only (@ipv6@)
# and dual stack; @mgmt@ stays up in every mode. The same on NixOS and FreeBSD,
# where the guest's NICs are named after their network. ./config.nix fills in
# the networks and the resolvers.
set -u
# Nothing here reads input. Without this, rc scripts and dhclient read what
# follows on the terminal, such as the next pasted command.
exec </dev/null

mgmt=@mgmt@
ipv4=@ipv4@
ipv6=@ipv6@
dns4=@dns4@
dns6=@dns6@

os=$(uname)

usage() {
	cat <<'USAGE'
Usage: netmode <mode>

  ipv4-only  @ipv4@ up, @ipv6@ down; DNS from @ipv4@ (@dns4@)
  ipv6-only  @ipv6@ up, @ipv4@ down; DNS64 (@dns6@)
  dual       both up; DNS64 (@dns6@)
  status     the mode, links, default routes and resolv.conf
USAGE
	if [ "$os" = FreeBSD ]; then
		echo "  setup      configure rc.conf for netmode; once, from the first boot"
	fi
	cat <<'USAGE'

A mode is kept across reboots, dual by default. @mgmt@ is never touched.
USAGE
}

# Atomically, so a resolver never reads a partial file.
write_resolv_conf() {
	_tmp=$(mktemp /etc/.resolv.conf.XXXXXX) || return 1
	printf 'nameserver %s\n' "$1" >"$_tmp" &&
		chmod 644 "$_tmp" &&
		mv -f "$_tmp" /etc/resolv.conf
}

# Per OS: bringing the links up and down, the default routes of IPv$1
# (default_routes), whether one is on link $2 (has_default_route), keeping the
# mode (save_mode, saved_mode) and the links' status (links_status).
case $os in
Linux)
	# networkd brings the links up and down: their DHCP and RAs come and go
	# with them, and so do the routes.
	ipv4_up() { networkctl up "$ipv4"; }
	ipv4_down() { networkctl down "$ipv4"; }
	ipv6_up() { networkctl up "$ipv6"; }
	ipv6_down() { networkctl down "$ipv6"; }

	default_routes() { ip -"$1" route show default; }
	has_default_route() { [ -n "$(ip -"$1" route show default dev "$2")" ]; }

	save_mode() { mkdir -p "$(dirname @modeFile@)" && echo "$1" >@modeFile@; }
	saved_mode() { cat @modeFile@ 2>/dev/null; }

	links_status() { networkctl --no-pager list "$ipv4" "$ipv6"; }
	;;
FreeBSD)
	# Routes are read and changed in FIB 0 only: SpoofDPI uses the others.

	af() { if [ "$1" = 4 ]; then echo inet; else echo inet6; fi; }

	# The interface of the IPv$1 default route; empty if none.
	default_route_if() {
		route -n get -"$(af "$1")" default -fib 0 2>/dev/null |
			awk '$1 == "interface:" { print $2 }'
	}

	default_routes() { netstat -rn -F 0 -f "$(af "$1")" | awk '$1 == "default"'; }
	has_default_route() { [ "$(default_route_if "$1")" = "$2" ]; }

	# Deletes what is left of the IPv$1 default route once its link is down;
	# the mode's final check tells whether it stays away.
	delete_default_route() {
		if [ -n "$(default_route_if "$1")" ]; then
			route -nq delete -"$(af "$1")" default -fib 0
		fi
	}

	ipv4_up() {
		service netif start "$ipv4" >/dev/null || return 1
		# devd usually starts dhclient on link up; this covers a missed
		# event. The default route check tells whether it worked.
		service dhclient quietstart "$ipv4" >/dev/null 2>&1 || :
	}

	ipv4_down() {
		# dhclient leaves no pid file where netif looks: it warns, but
		# dhclient exits by itself once the link is down.
		service netif stop "$ipv4" 2>&1 >/dev/null | grep -v '^dhclient not running?' >&2
		delete_default_route 4
	}

	# netif sends a router solicitation itself (rtsol), rtsold keeps at it.
	ipv6_up() { service netif start "$ipv6" >/dev/null; }

	# The kernel keeps a router learned from RAs past the link going down and
	# would put its route back: flush the default router list first.
	ipv6_down() {
		service netif stop "$ipv6" >/dev/null &&
			ndp -R &&
			delete_default_route 6
	}

	save_mode() { sysrc netmode_mode="$1" >/dev/null; }
	saved_mode() { sysrc -n netmode_mode 2>/dev/null; }

	# Each link's flags and addresses.
	links_status() {
		for _if in "$ipv4" "$ipv6"; do
			ifconfig "$_if" | head -n 1
			ifconfig "$_if" | awk '$1 == "inet" || $1 == "inet6" { print " " $0 }'
		done
	}

	# rc.conf for netmode, on top of what the seed's network-config wrote to
	# /etc/rc.conf.d/network (the NICs' names, $mgmt's fixed address, DHCP on
	# $ipv4). The image's ifconfig_DEFAULT would run DHCP on $ipv6 and accept
	# RAs on every NIC.
	setup() {
		# Stopped under the old config, so its DHCP client stops too.
		service netif stop "$ipv6" >/dev/null || return 1
		if sysrc -n ifconfig_DEFAULT >/dev/null 2>&1; then
			sysrc -x ifconfig_DEFAULT || return 1
		fi
		sysrc \
			"ifconfig_${mgmt}_ipv6=inet6 ifdisabled" \
			"ifconfig_${ipv4}_ipv6=inet6 ifdisabled" \
			"ifconfig_${ipv6}=up" \
			"ifconfig_${ipv6}_ipv6=inet6 accept_rtadv" \
			rtsold_enable=YES \
			netmode_enable=YES || return 1
		# Applied now too, without restarting $mgmt or $ipv4.
		for _if in "$mgmt" "$ipv4"; do
			ifconfig "$_if" inet6 -accept_rtadv ifdisabled || return 1
		done
		if ! service rtsold status >/dev/null 2>&1; then
			service rtsold start >/dev/null || return 1
		fi
		echo "netmode: set up; 'service netmode start' applies the mode"
	}
	;;
*)
	echo "netmode: unsupported OS: $os" >&2
	exit 1
	;;
esac

# Waits up to $3 seconds for an IPv$1 default route on link $2.
wait_default_route() {
	_i=0
	while [ "$_i" -lt "$3" ]; do
		if has_default_route "$1" "$2"; then
			return 0
		fi
		sleep 1
		_i=$((_i + 1))
	done
	echo "netmode: no IPv$1 default route on $2 after ${3}s" >&2
	return 1
}

assert_no_default_route() {
	_routes=$(default_routes "$1")
	if [ -n "$_routes" ]; then
		echo "netmode: unexpected IPv$1 default route:" >&2
		echo "$_routes" >&2
		return 1
	fi
}

status() {
	echo "mode: $(saved_mode || echo "unset (dual at boot)")"
	echo
	links_status
	echo
	echo "IPv4 default routes:"
	default_routes 4
	echo "IPv6 default routes:"
	default_routes 6
	echo
	echo "/etc/resolv.conf:"
	cat /etc/resolv.conf 2>/dev/null || echo "(none)"
}

mode=${1:-}
case $mode in
ipv4-only | ipv6-only | dual) ;;
setup)
	if [ "$os" != FreeBSD ]; then
		usage >&2
		exit 2
	fi
	;;
status)
	status
	exit
	;;
"" | -h | --help | help)
	usage
	exit
	;;
*)
	usage >&2
	exit 2
	;;
esac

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
save_mode "$mode" || exit 1

# IPv6 waits longer: its route comes from an RA.
case $mode in
ipv4-only)
	wait_default_route 4 "$ipv4" 30 &&
		assert_no_default_route 6
	;;
ipv6-only)
	wait_default_route 6 "$ipv6" 120 &&
		assert_no_default_route 4
	;;
dual)
	wait_default_route 4 "$ipv4" 30 &&
		wait_default_route 6 "$ipv6" 120
	;;
esac || exit 1
echo "netmode: $mode"

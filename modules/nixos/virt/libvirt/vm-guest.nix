# `vm-guest`: runs the guests, and (`vm-guest define`, from the service below)
# applies the definitions built by ./guests.nix.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.modules.virt.libvirt;
  built = cfg.built;

  # name -> "field" as a bash associative array literal.
  table =
    field:
    lib.concatStrings (
      lib.mapAttrsToList (name: g: "[${name}]=${lib.escapeShellArg (toString g.${field})} ") built.guests
    );

  vmGuest = pkgs.writeShellApplication {
    name = "vm-guest";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.diffutils
      pkgs.gnugrep
      pkgs.libvirt
      # The system's nix, to build a `flake` guest's image.
      config.nix.package
      pkgs.openssh
      pkgs.qemu-utils
      pkgs.xz
    ];
    text = ''
      usage() {
        cat <<'USAGE'
      Usage: vm-guest <command> [name]

        up       start, after the guests it depends on (returns once those
                 answer ssh; ssh also waits for the guest itself).
                 Without a name: every guest
        down     shut down (forced after 60s). Without a name: every guest
        list     show the guests, their state and fixed addresses
        ssh      start if needed, then ssh in (extra args go to ssh)
        reboot   reboot (asks the guest, like down)
        console  attach to the serial console (detach: Ctrl-])
        screenshot [file]
                 save the guest's screen (Windows: watch its install)
        reinstall
                 erase the disk and reinstall from the image; the next boot
                 is a first boot again. Asks first.

      [name] may be omitted when there is one guest; up and down without
      one act on all.
      USAGE
      }

      virsh() { command virsh -c qemu:///system "$@"; }

      guests=(${lib.concatStringsSep " " (lib.attrNames built.guests)})
      declare -A source=(${table "source"}) image=(${table "image"}) flake=(${table "flake"})
      declare -A disk=(${table "disk"}) size=(${table "size"}) domain=(${table "domain"})
      declare -A ip=(${table "ip"}) other_ips=(${table "otherIps"}) depends_on=(${table "dependsOn"})
      networks=(${lib.escapeShellArgs (map (n: n.name) built.networks)})
      declare -A network_xml=(${
        lib.concatMapStrings (n: "[${n.name}]=${lib.escapeShellArg "${n.xml}"} ") built.networks
      })
      state_dir=${lib.escapeShellArg cfg.stateDir}

      # A `flake` guest's image, built from the flake at $NIXOS_CONFIG: prints the
      # qcow2's path. Only as a user: root must not build from a user's checkout.
      # Run in $(...), where errexit is off: failures return explicitly.
      build_nixos_image() {
        local name=$1 out
        if [ "$EUID" -eq 0 ]; then
          echo "vm-guest: $name's image is built from your flake checkout; run vm-guest as your user, not root" >&2
          return 1
        fi
        if [ -z "''${NIXOS_CONFIG:-}" ]; then
          echo "vm-guest: NIXOS_CONFIG is not set; it names the flake that builds $name's image" >&2
          return 1
        fi
        echo "vm-guest: building the image of $name from $NIXOS_CONFIG" >&2
        out=$(nix build --no-link --print-out-paths \
          "$NIXOS_CONFIG#nixosConfigurations.''${flake[$name]}.config.system.build.images.qemu") || return 1
        local qcow2=("$out"/*.qcow2)
        if [ ''${#qcow2[@]} -ne 1 ] || [ ! -f "''${qcow2[0]}" ]; then
          echo "vm-guest: expected one .qcow2 in $out" >&2
          return 1
        fi
        echo "''${qcow2[0]}"
      }

      # The guest's disk, from its image, if it has none. A `windows` guest's
      # is blank: it starts from the installation ISO, and is marked as
      # installing until ssh answers.
      create_disk() {
        local name=$1
        [ -e "''${disk[$name]}" ] && return 0
        echo "vm-guest: creating the disk of $name" >&2
        local tmp="''${disk[$name]}.tmp.$$" src
        # Not for other users: it holds the guest's keys and test data.
        umask 007
        case ''${source[$name]} in
          image)
            xz -dc "''${image[$name]}" >"$tmp"
            qemu-img resize -q "$tmp" "''${size[$name]}G"
            ;;
          flake)
            src=$(build_nixos_image "$name")
            cp "$src" "$tmp"
            # Copied from the store, read-only.
            chmod u+w "$tmp"
            qemu-img resize -q "$tmp" "''${size[$name]}G"
            ;;
          windows)
            qemu-img create -q -f qcow2 "$tmp" "''${size[$name]}G"
            : >"''${disk[$name]}.installing"
            ;;
        esac
        mv "$tmp" "''${disk[$name]}"
      }

      is_running() { [ "$(virsh domstate "$1" 2>/dev/null)" = "running" ]; }

      # Start the guest, creating its disk first if it has none.
      start() {
        local name=$1
        create_disk "$name"
        is_running "$name" || virsh start "$name" >/dev/null
        if [ -e "''${disk[$name]}.installing" ]; then
          echo "vm-guest: $name is installing Windows (about 30 min); vm-guest ssh waits for it," >&2
          echo "          and vm-guest screenshot $name shows its screen" >&2
        fi
      }

      # Start the guests $1 depends on, and wait for their ssh.
      start_dependencies() {
        local deps dep
        read -r -a deps <<<"''${depends_on[$1]}"
        for dep in "''${deps[@]}"; do
          start "$dep"
          wait_ssh "$dep"
        done
      }

      # Shut the running ones of the guests given down, together; those still
      # running after 60s are forced off.
      shut_down() {
        local name running=()
        for name in "$@"; do
          if is_running "$name"; then
            virsh shutdown "$name" >/dev/null
            running+=("$name")
          fi
        done
        for _ in $(seq 60); do
          local left=()
          for name in "''${running[@]}"; do
            is_running "$name" && left+=("$name")
          done
          running=("''${left[@]}")
          [ ''${#running[@]} -eq 0 ] && return 0
          sleep 1
        done
        for name in "''${running[@]}"; do
          echo "vm-guest: $name did not shut down; forcing it off" >&2
          virsh destroy "$name" >/dev/null
        done
      }

      wait_ssh() {
        local name=$1 i limit=180
        # Windows Setup and the setup after it: ssh answers last.
        [ -e "''${disk[$name]}.installing" ] && limit=3600
        for i in $(seq "$limit"); do
          if timeout 1 bash -c ">/dev/tcp/''${ip[$name]}/22" 2>/dev/null; then
            rm -f "''${disk[$name]}.installing"
            return 0
          fi
          [ "$i" = 1 ] && echo "vm-guest: waiting for ssh on $name (''${ip[$name]})" >&2
          sleep 1
        done
        echo "vm-guest: ssh on $name is not reachable" >&2
        return 1
      }

      # A network from its XML, if that changed since it was last applied; then
      # autostarted and started.
      define_network() {
        local net=$1 net_xml=$2 applied="$state_dir/$1.xml"
        if ! cmp -s "$net_xml" "$applied"; then
          if virsh net-info "$net" >/dev/null 2>&1; then
            virsh net-destroy "$net" >/dev/null 2>&1 || true
          fi
          virsh net-define "$net_xml" >/dev/null
          cp "$net_xml" "$applied"
        fi
        virsh net-autostart "$net" >/dev/null
        if ! virsh net-info "$net" | grep -q '^Active: *yes'; then
          virsh net-start "$net" >/dev/null
        fi
      }

      # Run by the service, as root: the networks, then each guest's disk and
      # definition. A running guest gets a changed definition at its next
      # start; a changed network is restarted, which cuts the guests off it.
      # A `flake` guest's disk is left to `vm-guest` as the user (see
      # build_nixos_image), when it first starts the guest.
      define() {
        local net
        for net in "''${networks[@]}"; do
          define_network "$net" "''${network_xml[$net]}"
        done

        local name
        for name in "''${guests[@]}"; do
          if [ "''${source[$name]}" = image ] || [ "''${source[$name]}" = windows ]; then
            create_disk "$name"
          fi
          virsh define "''${domain[$name]}" >/dev/null
          virsh autostart --disable "$name" >/dev/null
        done
      }

      cmd=''${1:-}
      [ $# -gt 0 ] && shift
      case $cmd in
        define) define; exit ;;
        list)
          for g in "''${guests[@]}"; do
            printf '%-20s %-12s %-15s %s\n' "$g" "$(virsh domstate "$g" 2>/dev/null || echo undefined)" "''${ip[$g]}" "''${other_ips[$g]}"
          done
          exit
          ;;
        "" | -h | --help | help) usage; exit ;;
        # Without a name: every guest, each after the ones it depends on.
        up | down)
          if [ $# -eq 0 ]; then
            if [ "$cmd" = up ]; then
              for g in "''${guests[@]}"; do
                start_dependencies "$g"
                start "$g"
              done
            else
              shut_down "''${guests[@]}"
            fi
            exit
          fi
          ;;
      esac

      # The guest name, which may be omitted when there is one.
      name=""
      if [ $# -gt 0 ] && [ -n "''${disk[$1]+x}" ]; then
        name=$1
        shift
      elif [ ''${#guests[@]} -eq 1 ]; then
        name=''${guests[0]}
      else
        echo "vm-guest: name a guest: ''${guests[*]}" >&2
        exit 2
      fi

      case $cmd in
        up)
          start_dependencies "$name"
          start "$name"
          ;;
        down)
          shut_down "$name"
          ;;
        ssh)
          start_dependencies "$name"
          start "$name"
          wait_ssh "$name"
          exec ssh "$name" "$@"
          ;;
        console)
          if [ "''${source[$name]}" = windows ]; then
            echo "vm-guest: $name's serial console is unused; see its screen with vm-guest screenshot $name" >&2
          fi
          exec virsh console "$name"
          ;;
        screenshot)
          if ! is_running "$name"; then
            echo "vm-guest: $name is not running" >&2
            exit 1
          fi
          # Without a file, virsh names it after the guest, the time and the
          # image type QEMU gives; it says which.
          virsh screenshot "$name" ''${1:+--file "$1"}
          ;;
        reboot)
          if ! is_running "$name"; then
            echo "vm-guest: $name is not running" >&2
            exit 1
          fi
          virsh reboot "$name" >/dev/null
          ;;
        reinstall)
          echo "vm-guest: everything on $name is erased, and it is reinstalled from the image." >&2
          echo "          Its next boot is a first boot again." >&2
          # No answer (no input) cancels.
          answer=""
          read -r -p "Reinstall $name? [y/N] " answer || true
          case $answer in
            [yY] | [yY][eE][sS]) ;;
            *) echo "vm-guest: cancelled" >&2; exit 1 ;;
          esac
          if is_running "$name"; then virsh destroy "$name" >/dev/null; fi
          rm -f "''${disk[$name]}" "''${disk[$name]}.installing"
          create_disk "$name"
          echo "vm-guest: $name is reinstalled; start it with vm-guest up" >&2
          ;;
        *)
          usage >&2
          exit 2
          ;;
      esac
    '';
  };

  # zsh completion: commands, then a guest name.
  completion =
    pkgs.writeTextDir "share/zsh/site-functions/_vm-guest"
      #sh
      ''
        #compdef vm-guest
        local -a commands guests
        commands=(
          'up:start a guest (without one: all)'
          'down:shut a guest down (without one: all)'
          'reboot:reboot a guest'
          'list:show the guests, their state and addresses'
          'ssh:start a guest if needed, then ssh in'
          'console:attach to the serial console'
          'screenshot:save the screen as an image'
          'reinstall:erase the disk and reinstall from the image'
        )
        guests=(${lib.escapeShellArgs (lib.attrNames built.guests)})

        if (( CURRENT == 2 )); then
          _describe -t commands 'vm-guest command' commands
          return
        fi
        case $words[2] in
          list|help) ;;
          *)
            (( CURRENT == 3 )) && _describe -t guests 'guest' guests
            ;;
        esac
      '';
in
lib.mkIf cfg.enable {
  environment.systemPackages = [
    vmGuest
    completion
  ];

  systemd.services.vm-define = {
    description = "Define the libvirt networks and VM guests";
    after = [
      "libvirtd.service"
      "systemd-tmpfiles-setup.service"
    ];
    requires = [ "libvirtd.service" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${vmGuest}/bin/vm-guest define";
    };
  };
}

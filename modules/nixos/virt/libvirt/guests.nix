# Builds, per guest: the downloaded image and its seed ISO (`image` guests;
# for a `windows` image, its installation ISO and setup ISO) and the domain
# XML; and the networks' XML. ./vm-guest.nix applies them.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.modules.virt.libvirt;
  images = import ./images.nix;
  yaml = pkgs.formats.yaml { };
  inherit (import ./lib.nix { inherit lib; }) mkUuid macOn;
  mkWindowsSetup = import ./windows {
    inherit
      lib
      pkgs
      cfg
      macOn
      ;
  };

  # NoCloud seed, read by FreeBSD's nuageinit on the first boot only (the image
  # has a /firstboot marker). A new seed needs a new disk: `vm-guest reinstall`.
  mkSeed =
    name: g:
    let
      metaData = yaml.generate "meta-data" { local-hostname = name; };
      # Network config version 2, in the subset nuageinit reads: each NIC,
      # matched by MAC, is named after its network (rc.conf
      # ifconfig_<vtnetN>_name, so later rc.conf keys use the new name). On a
      # network with an address, it is also configured: a fixed address on a
      # network without forward is set statically, as DHCP there could still
      # bring a default route or DNS, and nuageinit cannot refuse them. A bare
      # bridge's NIC is only named, and otherwise left to the guest.
      ethernet =
        i:
        let
          network = cfg.networks.${i.network};
        in
        {
          match.macaddress = macOn name i.network;
          set-name = i.network;
        }
        // (
          if network.address == null then
            { }
          else if network.forward == null && i.ip != null then
            { addresses = [ "${i.ip}/${lib.last (lib.splitString "/" network.address)}" ]; }
          else
            { dhcp4 = true; }
        );
      ethernets = lib.listToAttrs (map (i: lib.nameValuePair i.network (ethernet i)) g.interfaces);
      networkConfig = yaml.generate "network-config" {
        version = 2;
        inherit ethernets;
      };
      userData = yaml.generate "user-data" {
        hostname = name;
        ssh_pwauth = false;
        # Installed before users are set up, so sudo works for them.
        packages = [ "sudo" ] ++ g.packages;
        # Without "default", no freebsd/freebsd user is created.
        users = [
          {
            name = g.user;
            groups = "wheel";
            shell = "/bin/sh";
            sudo = "ALL=(ALL) NOPASSWD:ALL";
            lock_passwd = true;
            ssh_authorized_keys = g.authorizedKeys;
          }
        ];
        runcmd = g.firstBoot;
        # Deferred: written after the packages are installed, so into the
        # directories they create too (nuageinit creates none).
        write_files = lib.mapAttrsToList (path: f: {
          inherit path;
          inherit (f) content permissions;
          defer = true;
        }) g.files;
      };
    in
    pkgs.runCommand "${name}-seed.iso" { nativeBuildInputs = [ pkgs.xorriso ]; } ''
      mkdir cidata
      cp ${metaData} cidata/meta-data
      ${lib.optionalString (ethernets != { }) "cp ${networkConfig} cidata/network-config"}
      { echo '#cloud-config'; cat ${userData}; } > cidata/user-data
      xorriso -as mkisofs -quiet -volid cidata -joliet -rock -output $out cidata
    '';

  mkGuest =
    name: g:
    let
      fromImage = g.image != null;
      imageInfo = if fromImage then images.${g.image}.${g.arch} else null;
      windows = fromImage && imageInfo.kind == "windows";
      disk = "${cfg.stateDir}/${name}.qcow2";
      seed =
        if windows then
          mkWindowsSetup name g
        else if fromImage then
          mkSeed name g
        else
          null;
      # A read-only ISO in the store: libvirt must not relabel it.
      cdrom = file: dev: extra: ''
        <disk type="file" device="cdrom">
          <driver name="qemu" type="raw"/>
          <source file="${file}">
            <seclabel model="dac" relabel="no"/>
          </source>
          <target dev="${dev}" bus="sata"/>
          <readonly/>
          ${extra}
        </disk>'';
      # Windows has drivers for neither virtio disks nor virtio NICs: SATA
      # and e1000e instead, and the disk first, then the installation ISO,
      # which a blank disk falls through to.
      diskXml =
        if windows then
          ''
            <disk type="file" device="disk">
              <driver name="qemu" type="qcow2" discard="unmap"/>
              <source file="${disk}"/>
              <target dev="sda" bus="sata"/>
              <boot order="1"/>
            </disk>
            ${cdrom image "sdb" ''<boot order="2"/>''}
            ${cdrom seed "sdc" ""}''
        else
          ''
            <disk type="file" device="disk">
              <driver name="qemu" type="qcow2" discard="unmap"/>
              <source file="${disk}"/>
              <target dev="vda" bus="virtio"/>
            </disk>
            ${lib.optionalString fromImage (cdrom seed "sda" "")}'';
      interface = i: ''
        <interface type="network">
          <source network="${i.network}"/>
          <mac address="${macOn name i.network}"/>
          <model type="${if windows then "e1000e" else "virtio"}"/>
        </interface>'';
      # In this order: libvirt gives them PCI slots in it.
      interfaces = lib.concatMapStringsSep "\n" interface g.interfaces;
      image = if fromImage then pkgs.fetchurl { inherit (imageInfo) url sha256; } else null;
    in
    {
      inherit disk seed image;
      inherit (g) flake dependsOn;
      # How vm-guest creates the disk.
      source =
        if windows then
          "windows"
        else if fromImage then
          "image"
        else
          "flake";
      ip = g.sshAddress;
      # The other fixed addresses, for `vm-guest list`.
      otherIps = lib.remove g.sshAddress (lib.filter (ip: ip != null) (map (i: i.ip) g.interfaces));
      size = g.disk;
      # `image` is downloaded here (for `windows`, the installation ISO).
      # `flake`: built from this flake by `vm-guest`, so the host's closure
      # does not hold it.
      #
      # BIOS boot (the FreeBSD image also has an EFI partition, a flake's
      # `images.qemu` is BIOS only, Windows Server needs no UEFI). A serial
      # console; Windows also gets a display, on the host only, for `vm-guest
      # console`, and Hyper-V enlightenments.
      domain = pkgs.writeText "${name}.xml" ''
        <domain type="kvm">
          <name>${name}</name>
          <uuid>${mkUuid name}</uuid>
          <memory unit="GiB">${toString g.memory}</memory>
          <vcpu>${toString g.cpu}</vcpu>
          <os>
            <type arch="${g.arch}" machine="q35">hvm</type>
            ${lib.optionalString (!windows) ''<boot dev="hd"/>''}
          </os>
          ${
            if windows then
              ''<features><acpi/><apic/><hyperv mode="passthrough"/></features>''
            else
              "<features><acpi/><apic/></features>"
          }
          <cpu mode="host-passthrough"/>
          ${
            if windows then
              ''<clock offset="utc"><timer name="hypervclock" present="yes"/></clock>''
            else
              ''<clock offset="utc"/>''
          }
          <on_poweroff>destroy</on_poweroff>
          <on_reboot>restart</on_reboot>
          <on_crash>destroy</on_crash>
          <devices>
            ${diskXml}
            ${interfaces}
            <serial type="pty"><target port="0"/></serial>
            <console type="pty"><target type="serial" port="0"/></console>
            ${
              if windows then
                ''
                  <graphics type="vnc" autoport="yes" listen="127.0.0.1"/>
                  <video><model type="vga"/></video>
                  <input type="tablet" bus="usb"/>''
              else
                ''<rng model="virtio"><backend model="random">/dev/urandom</backend></rng>''
            }
          </devices>
        </domain>
      '';
    };

  # Guests' fixed addresses on a network: { name, mac, ip } each.
  reservations =
    network:
    lib.concatLists (
      lib.mapAttrsToList (
        name: g:
        map (i: {
          inherit name;
          inherit (i) ip;
          mac = macOn name network;
        }) (lib.filter (i: i.network == network && i.ip != null) g.interfaces)
      ) cfg.guests
    );

  mkNetwork =
    name: n:
    let
      address = lib.splitString "/" n.address;
      range = lib.splitString "-" n.dhcpRange;
    in
    {
      inherit name;
      xml = pkgs.writeText "${name}.xml" ''
        <network>
          <name>${name}</name>
          <uuid>${mkUuid "network:${name}"}</uuid>
          ${lib.optionalString (n.forward != null) ''<forward mode="${n.forward}"/>''}
          <bridge name="${n.bridge}" stp="on" delay="0"/>
          ${lib.optionalString (n.address != null) ''
            <ip address="${lib.head address}" prefix="${lib.last address}">
              <dhcp>
                ${lib.optionalString (
                  n.dhcpRange != null
                ) ''<range start="${lib.head range}" end="${lib.last range}"/>''}
                ${lib.concatMapStrings (r: ''
                  <host mac="${r.mac}" name="${r.name}" ip="${r.ip}"/>
                '') (reservations name)}
              </dhcp>
            </ip>''}
        </network>
      '';
    };

  networks = lib.mapAttrsToList mkNetwork cfg.networks;
in
{
  options.modules.virt.libvirt.built = lib.mkOption {
    type = lib.types.raw;
    internal = true;
    readOnly = true;
    description = "Built networks' XML ({ name; xml; } each, in definition order) and per-guest artifacts, for ./vm-guest.nix.";
  };

  config.modules.virt.libvirt.built = {
    inherit networks;
    guests = lib.mapAttrs mkGuest cfg.guests;
  };
}

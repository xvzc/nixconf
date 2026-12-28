# A `windows` image guest's setup ISO, attached next to the installation ISO.
#
# On a blank disk the guest starts from the installation ISO, and Windows
# Setup installs it unattended: it reads Autounattend.xml from the root of this
# ISO by itself. Server Core (image index 1: Standard, without the Desktop
# Experience) goes on the whole disk (BIOS, MBR). At the end of Setup,
# SetupComplete.cmd runs ./setup.ps1 as SYSTEM, before any logon:
# it names the NICs after their networks, sets the fixed addresses, makes the
# login user with its ssh key, starts sshd for vmnet only, and installs
# `netmode` (../netmode/netmode.ps1). The guest is then used over ssh, like
# the others; it has no password anyone knows. Its log is
# C:\ProgramData\nixos-setup\setup.log.
{
  lib,
  pkgs,
  cfg,
  macOn,
}:
name: g:
let
  netmode = import ../netmode/config.nix;

  # Each NIC, matched by MAC (Windows' form), named after its network, and
  # configured as an `image` guest's seed does: a fixed address on a network
  # without forward statically, DHCP on one with an address, a bare bridge's
  # left to netmode.
  interface =
    i:
    let
      network = cfg.networks.${i.network};
      config =
        if network.address == null then
          "none"
        else if network.forward == null && i.ip != null then
          "static"
        else
          "dhcp";
    in
    {
      inherit (i) network;
      mac = lib.toUpper (lib.replaceStrings [ ":" ] [ "-" ] (macOn name i.network));
      inherit config;
    }
    // lib.optionalAttrs (config == "static") {
      address = i.ip;
      prefixLength = lib.toInt (lib.last (lib.splitString "/" network.address));
    };

  guest = pkgs.writeText "guest.json" (
    builtins.toJSON {
      hostname = name;
      inherit (g) user authorizedKeys;
      interfaces = map interface g.interfaces;
    }
  );

  component = cname: body: ''
    <component name="${cname}" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      ${body}
    </component>'';
  english =
    cname:
    component cname ''
      <InputLocale>en-US</InputLocale>
      <SystemLocale>en-US</SystemLocale>
      <UILanguage>en-US</UILanguage>
      <UserLocale>en-US</UserLocale>'';

  # Setup needs an Administrator password to finish; this one is public, and
  # ./setup.ps1 replaces it with a random one nobody keeps.
  setupPassword = "Nixconf-Setup-1";

  autounattend = pkgs.writeText "Autounattend.xml" ''
    <?xml version="1.0" encoding="utf-8"?>
    <unattend xmlns="urn:schemas-microsoft-com:unattend">
      <settings pass="windowsPE">
        ${english "Microsoft-Windows-International-Core-WinPE"}
        ${component "Microsoft-Windows-Setup" ''
          <DiskConfiguration>
            <Disk>
              <DiskID>0</DiskID>
              <WillWipeDisk>true</WillWipeDisk>
              <CreatePartitions>
                <CreatePartition><Order>1</Order><Type>Primary</Type><Size>500</Size></CreatePartition>
                <CreatePartition><Order>2</Order><Type>Primary</Type><Extend>true</Extend></CreatePartition>
              </CreatePartitions>
              <ModifyPartitions>
                <ModifyPartition><Order>1</Order><PartitionID>1</PartitionID><Active>true</Active><Format>NTFS</Format><Label>System</Label></ModifyPartition>
                <ModifyPartition><Order>2</Order><PartitionID>2</PartitionID><Format>NTFS</Format><Label>Windows</Label><Letter>C</Letter></ModifyPartition>
              </ModifyPartitions>
            </Disk>
          </DiskConfiguration>
          <ImageInstall>
            <OSImage>
              <InstallFrom>
                <MetaData><Key>/IMAGE/INDEX</Key><Value>1</Value></MetaData>
              </InstallFrom>
              <InstallTo><DiskID>0</DiskID><PartitionID>2</PartitionID></InstallTo>
            </OSImage>
          </ImageInstall>
          <UserData>
            <AcceptEula>true</AcceptEula>
          </UserData>''}
      </settings>
      <settings pass="specialize">
        ${component "Microsoft-Windows-Shell-Setup" ''
          <ComputerName>${lib.escapeXML name}</ComputerName>
          <TimeZone>UTC</TimeZone>''}
        ${component "Microsoft-Windows-Deployment" ''
          <RunSynchronous>
            <RunSynchronousCommand>
              <Order>1</Order>
              <Description>The RTC is UTC (the domain's clock)</Description>
              <Path>reg add HKLM\SYSTEM\CurrentControlSet\Control\TimeZoneInformation /v RealTimeIsUniversal /t REG_DWORD /d 1 /f</Path>
            </RunSynchronousCommand>
            <RunSynchronousCommand>
              <Order>2</Order>
              <Description>Run setup.ps1 at the end of Setup</Description>
              <Path>cmd /c for %d in (D E F G H I) do @if exist %d:\SetupComplete.cmd (mkdir C:\Windows\Setup\Scripts &amp; copy /y %d:\SetupComplete.cmd C:\Windows\Setup\Scripts\)</Path>
            </RunSynchronousCommand>
          </RunSynchronous>''}
      </settings>
      <settings pass="oobeSystem">
        ${english "Microsoft-Windows-International-Core"}
        ${component "Microsoft-Windows-Shell-Setup" ''
          <UserAccounts>
            <AdministratorPassword>
              <Value>${setupPassword}</Value>
              <PlainText>true</PlainText>
            </AdministratorPassword>
          </UserAccounts>
          <OOBE>
            <HideEULAPage>true</HideEULAPage>
          </OOBE>''}
      </settings>
    </unattend>
  '';

  # Run by Setup as SYSTEM; the setup ISO is still attached.
  setupComplete = pkgs.writeText "SetupComplete.cmd" (
    lib.replaceStrings [ "\n" ] [ "\r\n" ] ''
      @echo off
      for %%d in (D E F G H I) do if exist %%d:\setup.ps1 (
        powershell.exe -NoProfile -ExecutionPolicy Bypass -File %%d:\setup.ps1
        exit /b 0
      )
    ''
  );
in
pkgs.runCommand "${name}-setup.iso"
  {
    nativeBuildInputs = [
      pkgs.libxml2
      pkgs.xorriso
    ];
  }
  ''
    mkdir setup
    xmllint --noout ${autounattend}
    cp ${autounattend} setup/Autounattend.xml
    cp ${setupComplete} setup/SetupComplete.cmd
    cp ${./setup.ps1} setup/setup.ps1
    cp ${guest} setup/guest.json
    cp ${pkgs.writeText "netmode.ps1" netmode.windowsScript} setup/netmode.ps1
    xorriso -as mkisofs -quiet -volid NIXSETUP -joliet -rock -output $out setup
  ''

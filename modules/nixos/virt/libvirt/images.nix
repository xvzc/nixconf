# Official VM images, by name (<os>-<version>) and arch, each of a `kind`:
#
# - cloud-init: a compressed qcow2, set up on its first boot by a cloud-init
#   (NoCloud) seed. The checksum is the one published next to it
#   (CHECKSUM.SHA256), for the compressed file.
# - windows: an installation ISO, installed unattended on the guest's first start
#   (see ./windows/default.nix). The URL is the one the download page's link
#   redirects to today, pinned to its build; the checksum is the file's (no
#   published one).
{
  "freebsd-15.1".x86_64 = {
    kind = "cloud-init";
    url = "https://download.freebsd.org/releases/VM-IMAGES/15.1-RELEASE/amd64/Latest/FreeBSD-15.1-RELEASE-amd64-BASIC-CLOUDINIT-ufs.qcow2.xz";
    sha256 = "e4ca4db889f8559c9b9dfcacc70405c038476f4b6d41649b152d3809a2ed9e1f";
  };

  # Windows Server 2025 evaluation (180 days; then `vm-guest reinstall`), from
  # https://www.microsoft.com/en-us/evalcenter/download-windows-server-2025
  # (ISO, English (United States): go.microsoft.com/fwlink/?linkid=2345730).
  "windows-server-2025".x86_64 = {
    kind = "windows";
    url = "https://software-static.download.prss.microsoft.com/dbazure/998969d5-f34g-4e03-ac9d-1f9786c66749/26100.32230.260111-0550.lt_release_svc_refresh_SERVER_EVAL_x64FRE_en-us.iso";
    sha256 = "7b052573ba7894c9924e3e87ba732ccd354d18cb75a883efa9b900ea125bfd51";
  };
}

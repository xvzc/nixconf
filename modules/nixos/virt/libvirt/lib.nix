{ lib }:
let
  hash = name: builtins.hashString "sha256" name;
in
rec {
  # Stable per name, so a guest keeps its UUID, MAC and so its address.
  mkUuid =
    name:
    let
      h = hash name;
    in
    "${lib.substring 0 8 h}-${lib.substring 8 4 h}-${lib.substring 12 4 h}-${lib.substring 16 4 h}-${lib.substring 20 12 h}";
  mkMac =
    name:
    let
      h = hash "mac:${name}";
    in
    "52:54:00:${lib.substring 0 2 h}:${lib.substring 2 2 h}:${lib.substring 4 2 h}";

  # A guest's MAC on a network.
  macOn = guest: network: mkMac "${guest}:${network}";
}

# Public keys only. A login key's `file` is a copy of `key` in the Nix store,
# for options that take a key file (identityFile, signing keys); its private
# half is in the 1Password agent.
let
  genKeyFile = key: builtins.toFile "key.pub" key;
  entry = key: {
    inherit key;
    file = genKeyFile key;
  };
in
{
  git = {
    xvzc = entry "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHZZ3IHZk+M07W5NhhKWLq0wmoFQ+xi4Mk8isnJcjVe5";
    work = entry "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIKtHXAUu74FYAyhBgsPTzvofhr0YDQ1SDWczpupcUjdc";
  };

  host = {
    nixos-desktop-01 = entry "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIIOn17UKMSvSOCQ6/XH+sqBjbpSbu+r0ECJEnVZ7niy";
    router = entry "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIJHA2a+fXiKvZfhqcqde7uat+uvx5VhXq0tdVpF1mjzW";
    vm-shared = entry "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILUs47Wzmg8MYHQUFJNDmUVerNuqpsPL9SvKi/ebu1g9";
  };

  # SSH server host keys for /etc/ssh/ssh_known_hosts, in the shape of
  # programs.ssh.knownHosts. GitHub's are published at https://api.github.com/meta.
  knownHosts = {
    github = {
      hostNames = [ "github.com" ];
      publicKey = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl";
    };
  };
}

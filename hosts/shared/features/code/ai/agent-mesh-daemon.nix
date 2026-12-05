# The agent-mesh daemon (dotfiles/shared/agent-mesh), built from nixpkgs' Python set.
# The unit tests run in the check phase; PROTOCOL.md is left out of the source
# so editing it does not rebuild the package.
{ lib, python3Packages }:
python3Packages.buildPythonApplication {
  pname = "agent-mesh";
  version = "1.0.0";
  pyproject = true;

  src = lib.fileset.toSource {
    root = ./dotfiles/shared/agent-mesh;
    fileset = lib.fileset.unions [
      ./dotfiles/shared/agent-mesh/pyproject.toml
      ./dotfiles/shared/agent-mesh/src
      ./dotfiles/shared/agent-mesh/tests
    ];
  };

  build-system = [ python3Packages.hatchling ];
  dependencies = with python3Packages; [
    paho-mqtt
    psutil
  ];
  nativeCheckInputs = [ python3Packages.pytestCheckHook ];

  pythonImportsCheck = [ "agent_mesh" ];

  meta.mainProgram = "agent-mesh";
}

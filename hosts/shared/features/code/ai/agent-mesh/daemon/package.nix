# The agent-mesh daemon (this directory), built from nixpkgs' Python set.
# The unit tests run in the check phase; PROTOCOL.md sits outside it, in ../,
# so editing it does not rebuild the package.
{ lib, python3Packages }:
python3Packages.buildPythonApplication {
  pname = "agent-mesh";
  version = "1.0.0";
  pyproject = true;

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml
      ./src
      ./tests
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

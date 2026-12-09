# Renders models as a Markdown list. Takes a list of
# `{ id; tags; explicitOnly ? false; }`, where `tags` is a string of comma-separated tags,
# strongest first; whitespace and newlines around each tag are ignored. An empty tag and
# any other attribute are errors.
{ lib }:
let
  allowedAttrs = [
    "id"
    "tags"
    "explicitOnly"
  ];

  # The tags in a comma-separated string.
  splitTags = t: map lib.trim (lib.splitString "," t);

  check =
    m:
    let
      label = "mkModelList: model '${m.id or "<no id>"}'";
      unknown = builtins.filter (k: !builtins.elem k allowedAttrs) (builtins.attrNames m);
    in
    if !(m ? id) || !builtins.isString m.id then
      throw "${label} needs a string `id`"
    else if !(m ? tags) || !builtins.isString m.tags || builtins.elem "" (splitTags m.tags) then
      throw "${label} needs `tags`, a string of comma-separated tags with none empty"
    else if unknown != [ ] then
      throw "${label} has unknown attributes: ${lib.concatStringsSep ", " unknown}"
    else
      m;

  renderModel =
    m0:
    let
      m = check m0;
    in
    lib.concatStringsSep "\n" (
      [
        "- `${m.id}`"
        "  - tags: `[${lib.concatStringsSep ", " (splitTags m.tags)}]`"
      ]
      ++ lib.optional (m.explicitOnly or false
      ) "  - may be selected only when explicitly requested by the user"
    );
in
models: lib.concatMapStringsSep "\n" renderModel models

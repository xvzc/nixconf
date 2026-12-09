# Splits a Markdown file into its YAML frontmatter and body, in pure Nix:
#   fromFrontmatter label file text  ->  { front; body; }
# The file starts with a `---` line, and the frontmatter runs to the next `---` line;
# `body` is the text after it. `front` is the frontmatter as Nix values. `label` and
# `file` prefix error messages, such as "mkAgents: agent 'lead' lead.md".
#
# The frontmatter is a block mapping in this subset of YAML 1.2 (core schema):
#   - keys of letters, digits, `_` and `-`, starting with a letter; no duplicates
#   - nested block mappings and block sequences (`- item`), indented with spaces by any
#     consistent width; a sequence may sit at the same indent as its parent key, and
#     an item may be a mapping (`- key: value`)
#   - plain, double-quoted (JSON escapes) and single-quoted (`''` escape) scalars
#   - block scalars `|` and `>`, with `-` or `+` chomping
#   - flow sequences of scalars, such as `[a, "b"]`
#   - full-line comments, blank lines, and a ` # comment` after a value
# Plain scalars resolve as in YAML: true/false, null/~, integers and floats become Nix
# values, and other text stays a string. A plain value after `key: ` may contain `: `,
# which strict YAML rejects, and is kept as text.
# Anything else is an error rather than a guess: tabs in indentation, anchors, aliases,
# tags, flow mappings, more than one document, duplicate keys, inconsistent
# indentation, multi-line plain or quoted scalars, explicit indentation indicators,
# and numbers Nix cannot hold such as `0x1F` or `.inf`.
{ lib }:
label: file: text:
let
  fail = msg: throw "${label} ${file} ${msg}";

  all = lib.splitString "\n" text;
  # Index of the closing `---`, the first one after the opening line.
  close = lib.findFirst (i: builtins.elemAt all i == "---") null (lib.range 1 (lib.length all - 1));

  lines = lib.sublist 1 (close - 1) all;
  n = lib.length lines;
  lineAt = builtins.elemAt lines;
  # Line numbers in messages count from the file's opening `---`, line 1.
  failAt = i: msg: fail "frontmatter line ${toString (i + 2)}: ${msg}";

  keyPattern = "[A-Za-z][A-Za-z0-9_-]*";
  doubleQuoted = ''"([^"\\]|\\["\\/bfnrt]|\\u[0-9a-fA-F]{4})*"'';
  singleQuoted = "'([^']|'')*'";
  # A plain scalar inside a flow sequence, which ends at `,` or `]`.
  flowPlain = "[^][{},\"' \t]([^][{},]*[^][{}, \t])?";
  # What may follow a scalar on its line.
  trailer = "([ \t]+#.*|[ \t]*)";

  isBlank = i: builtins.match "[ \t]*(#.*)?" (lineAt i) != null;
  # The first line at or after i that is not blank or a comment, or n.
  skip = i: if i < n && isBlank i then skip (i + 1) else i;

  # { indent; text; } of a structural line.
  info =
    i:
    let
      m = builtins.match "( *)(.*)" (lineAt i);
      rest = builtins.elemAt m 1;
    in
    if builtins.match "\t.*" rest != null then
      failAt i "has a tab in its indentation; indent with spaces"
    else if builtins.match "(---|\\.\\.\\.)([ \t].*)?" (lineAt i) != null then
      failAt i "starts another YAML document; only one is supported"
    else
      {
        indent = builtins.stringLength (builtins.head m);
        text = rest;
      };

  isItem = t: builtins.match "-( .*)?" t != null;
  trimStart = s: builtins.head (builtins.match "[ \t]*(.*)" s);

  # Why text starting with an unsupported YAML indicator is rejected, or null.
  indicatorError =
    t:
    let
      c = builtins.substring 0 1 t;
    in
    if c == "{" then
      "uses a flow mapping `{...}`, which is not supported"
    else if c == "&" || c == "*" || c == "!" then
      "uses an anchor, alias or tag (`&`, `*`, `!`), which is not supported"
    else if c == "%" || c == "@" || c == "`" then
      "starts with the reserved indicator `${c}`"
    else if builtins.match "[-?:]([ \t].*)?" t != null then
      "starts with the unsupported indicator `${c}` here"
    else
      null;

  # The Nix value of a plain scalar, resolved as YAML's core schema does.
  resolve =
    i: s:
    let
      int = builtins.match "([-+]?)0*([0-9]+)" s;
      float = builtins.match "([-+]?)(0*([0-9]+)(\\.([0-9]*))?|\\.([0-9]+))([eE][-+]?[0-9]+)?" s;
      at = builtins.elemAt float;
      orZero = d: if d == null || d == "" then "0" else d;
    in
    if
      builtins.elem s [
        "true"
        "True"
        "TRUE"
      ]
    then
      true
    else if
      builtins.elem s [
        "false"
        "False"
        "FALSE"
      ]
    then
      false
    else if
      builtins.elem s [
        "null"
        "Null"
        "NULL"
        "~"
      ]
    then
      null
    else if int != null then
      if builtins.stringLength (builtins.elemAt int 1) > 18 then
        failAt i "has the integer `${s}`, too large for Nix; quote it to keep a string"
      else
        (if builtins.head int == "-" then -1 else 1) * builtins.fromJSON (builtins.elemAt int 1)
    else if float != null then
      builtins.fromJSON (
        (if at 0 == "-" then "-" else "")
        + (if at 2 != null then orZero (at 2) + "." + orZero (at 4) else "0." + at 5)
        + (if at 6 == null then "" else at 6)
      )
    else if
      builtins.match "0x[0-9a-fA-F]+|0o[0-7]+|[-+]?\\.(inf|Inf|INF)|\\.(nan|NaN|NAN)" s != null
    then
      failAt i "has the number `${s}`, which is not supported; quote it to keep a string"
    else
      s;

  # The value of the inline scalar `raw`, which starts at a non-blank character on line
  # i. `context` is "value" after `key: `, "item" after `- `, or "flow" in `[...]`.
  scalarAt =
    i: context: raw:
    let
      c = builtins.substring 0 1 raw;
      quoted = builtins.match "(${doubleQuoted}|${singleQuoted})${trailer}" raw;
      plainParts = builtins.split "[ \t]#" raw;
      plain = lib.trim (builtins.head plainParts);
      hasColon = builtins.match "(.*:[ \t].*|.*:)" plain != null;
    in
    if c == "\"" || c == "'" then
      if quoted == null then
        failAt i "has a quoted scalar that is unterminated, spans lines, has an escape JSON lacks, or is followed by more than a comment: ${raw}"
      else if c == "\"" then
        builtins.fromJSON (builtins.replaceStrings [ "\t" ] [ "\\t" ] (builtins.head quoted))
      else
        builtins.replaceStrings [ "''" ] [ "'" ] (
          lib.removePrefix "'" (lib.removeSuffix "'" (builtins.head quoted))
        )
    else if c == "[" && context != "flow" then
      flowSequence i raw
    else if c == "|" || c == ">" then
      failAt i "has an unsupported block scalar header `${raw}`; use |, >, |-, >-, |+ or >+"
    else if indicatorError raw != null then
      failAt i (indicatorError raw)
    else if context == "flow" && lib.length plainParts > 1 then
      failAt i "has a comment inside a flow sequence"
    else if context != "value" && hasColon then
      failAt i "has a mapping key that is not supported here: ${plain}"
    else
      resolve i plain;

  # The flow sequence `raw` on line i, such as `[a, "b"]`, as a list.
  flowSequence =
    i: raw:
    let
      go =
        acc: s:
        let
          end = builtins.match "[ \t]*](.*)" s;
          item = builtins.match "[ \t]*(${doubleQuoted}|${singleQuoted}|${flowPlain})[ \t]*(]|,)(.*)" s;
          len = lib.length item;
          acc' = acc ++ [ (scalarAt i "flow" (builtins.head item)) ];
        in
        if end != null then
          {
            items = acc;
            rest = builtins.head end;
          }
        else if item == null then
          failAt i "has a flow sequence that is unterminated or holds something other than scalars: ${raw}"
        else if builtins.elemAt item (len - 2) == "]" then
          {
            items = acc';
            rest = lib.last item;
          }
        else
          go acc' (lib.last item);
      r = go [ ] (lib.removePrefix "[" raw);
    in
    if builtins.match trailer r.rest == null then
      failAt i "has more than a comment after a flow sequence: ${raw}"
    else
      r.items;

  # { value; next; } for the block scalar whose header `raw` is on line i, under a key
  # or `-` at column `parent`; next is the first line after it.
  blockScalar =
    i: parent: raw:
    let
      header = builtins.match "([|>])([-+]?)${trailer}" raw;
      style = builtins.head header;
      chomping = builtins.elemAt header 1;
      isEmpty = k: builtins.match " *" (lineAt k) != null;
      indentAt = k: builtins.stringLength (builtins.head (builtins.match "( *).*" (lineAt k)));

      firstText = lib.findFirst (k: !isEmpty k) n (lib.range (i + 1) (n - 1));
      hasContent = firstText < n && indentAt firstText > parent;
      width = if hasContent then indentAt firstText else parent + 1;
      end =
        if hasContent then
          lib.findFirst (k: !isEmpty k && indentAt k < width) n (lib.range firstText (n - 1))
        else
          firstText;
      tooLong = lib.findFirst (k: builtins.stringLength (lineAt k) > width) null (
        lib.range (i + 1) (firstText - 1)
      );

      # The block's lines without their indentation; empty lines are "".
      content = map (
        k:
        if isEmpty k && builtins.stringLength (lineAt k) <= width then
          ""
        else
          builtins.substring width (-1) (lineAt k)
      ) (lib.range (i + 1) (end - 1));
      lastText = lib.findFirst (k: builtins.elemAt content k != "") null (
        lib.reverseList (lib.range 0 (lib.length content - 1))
      );
      textLines = lib.take (lastText + 1) content;
      trailing = lib.length content - lastText - 1;

      # Folds lines as YAML's `>` does: a line break between two lines of text becomes a
      # space, each empty line between them a newline, and lines indented further keep
      # their line breaks.
      folded =
        (lib.foldl'
          (
            s: l:
            if l == "" then
              s // { pending = s.pending + 1; }
            else
              let
                kind = if builtins.match "[ \t].*" l != null then "more" else "text";
              in
              {
                out =
                  s.out
                  + (
                    if s.prev == null then
                      newlines s.pending
                    else if s.prev == "text" && kind == "text" then
                      (if s.pending == 0 then " " else newlines s.pending)
                    else
                      newlines (s.pending + 1)
                  )
                  + l;
                pending = 0;
                prev = kind;
              }
          )
          {
            out = "";
            pending = 0;
            prev = null;
          }
          textLines
        ).out;
      joined = if style == "|" then lib.concatStringsSep "\n" textLines else folded;
      newlines = k: lib.concatStrings (lib.replicate k "\n");
    in
    if header == null then
      failAt i "has an unsupported block scalar header `${raw}`; use |, >, |-, >-, |+ or >+"
    else if hasContent && tooLong != null then
      failAt tooLong "is a leading empty line of a block scalar with more spaces than its text"
    else
      {
        value =
          if !hasContent || lastText == null then
            (if chomping == "+" then newlines (lib.length content) else "")
          else if chomping == "-" then
            joined
          else if chomping == "+" then
            joined + newlines (trailing + 1)
          else
            joined + "\n";
        next = end;
      };

  # { value; next; } for the value whose inline text `raw` follows `key: ` or `- ` on
  # line i, under a key or `-` at column `parent`. `context` is "value" or "item".
  valueAfter =
    i: parent: context: raw:
    let
      c = builtins.substring 0 1 raw;
    in
    if raw == "" || c == "#" then
      nested i parent (context == "value")
    else if c == "|" || c == ">" then
      blockScalar i parent raw
    else
      {
        value = scalarAt i context raw;
        next = i + 1;
      };

  # { value; next; } for the block node under the key or `-` at column `parent` on line
  # i, or null when there is none. With `sameIndent`, a sequence at column `parent`
  # belongs to it too.
  nested =
    i: parent: sameIndent:
    let
      k = skip (i + 1);
      l = info k;
    in
    if k < n && l.indent > parent then
      if isItem l.text then sequence l.indent k l.text [ ] else mapping l.indent k l.text [ ]
    else if k < n && sameIndent && l.indent == parent && isItem l.text then
      sequence parent k l.text [ ]
    else
      {
        value = null;
        next = k;
      };

  # { value; next; } for the block mapping at column `indent` whose entry `t` is on line
  # i, after the entries `acc`.
  mapping =
    indent: i: t: acc:
    let
      m = builtins.match "(${keyPattern}):(.*)" t;
      key = builtins.head m;
      after = builtins.elemAt m 1;
      entry = valueAfter i indent "value" (trimStart after);
      acc' = acc ++ [
        {
          name = key;
          inherit (entry) value;
        }
      ];
      k = skip entry.next;
      l = info k;
    in
    if m == null then
      failAt i (
        if isItem t then
          "is a sequence item where a `key: value` entry is expected"
        else if indicatorError t != null then
          indicatorError t
        else
          "is not a `key: value` entry with a key of letters, digits, `_` and `-` (multi-line scalars need | or >): ${t}"
      )
    else if after != "" && builtins.match "[ \t].*" after == null then
      failAt i "needs a space after `${key}:`"
    else if builtins.any (e: e.name == key) acc then
      failAt i "repeats the key `${key}`"
    else if k < n && l.indent == indent then
      mapping indent k l.text acc'
    else if k < n && l.indent > indent then
      failAt k "is indented more than the entries before it"
    else
      {
        value = builtins.listToAttrs acc';
        next = k;
      };

  # { value; next; } for the block sequence at column `indent` whose item `t` is on
  # line i, after the items `acc`.
  sequence =
    indent: i: t: acc:
    let
      m = builtins.match "-(( +)(.*))?" t;
      rest = if builtins.head m == null then "" else builtins.elemAt m 2;
      column = indent + 1 + builtins.stringLength (builtins.elemAt m 1);
      item =
        if rest == "" || lib.hasPrefix "#" rest then
          nested i indent false
        else if builtins.match "${keyPattern}:([ \t].*)?" rest != null then
          mapping column i rest [ ]
        else if isItem rest then
          failAt i "has a nested sequence on one line (`- - `), which is not supported"
        else
          valueAfter i indent "item" rest;
      acc' = acc ++ [ item.value ];
      k = skip item.next;
      l = info k;
    in
    if k < n && l.indent == indent && isItem l.text then
      sequence indent k l.text acc'
    else if k < n && l.indent > indent then
      failAt k "is indented more than the items before it"
    else
      {
        value = acc';
        next = k;
      };

  top =
    let
      k = skip 0;
      l = info k;
    in
    if k >= n then
      { }
    else if l.indent != 0 then
      failAt k "is indented; top-level keys start at the beginning of the line"
    else
      (mapping 0 k l.text [ ]).value;
in
if all == [ ] || builtins.head all != "---" || close == null then
  fail "must start with a `---` frontmatter block"
else
  {
    front = top;
    body = lib.concatStringsSep "\n" (lib.drop (close + 1) all);
  }

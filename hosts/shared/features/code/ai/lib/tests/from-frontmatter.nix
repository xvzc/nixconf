# Tests for from-frontmatter.nix and for frontmatter that goes through render-markdown.nix
# and back. Evaluates to the failures from lib.runTests, an empty list when every test
# passes. To add a case, add an entry to `parses`, `rejects` or `roundTrips`.
{ lib }:
let
  fromFrontmatter = import ../from-frontmatter.nix { inherit lib; };
  md = import ../render-markdown.nix { inherit lib; };

  # A Markdown file whose frontmatter is the lines `front`.
  document = front: "---\n${front}---\nBody\n";
  parse = text: fromFrontmatter "test:" "SKILL.md" text;

  # The fully evaluated value, or "<throws>" when evaluating it throws.
  evaluated =
    v:
    let
      r = builtins.tryEval (builtins.deepSeq v v);
    in
    if r.success then r.value else "<throws>";
  throws = v: !(builtins.tryEval (builtins.deepSeq v v)).success;

  # { name; input; expected; view ? }: `input` is the frontmatter lines, and `expected`
  # the parsed frontmatter, or `view` of it when `view` is set.
  parses = [
    {
      name = "plain scalar";
      input = "a: hello world\n";
      expected.a = "hello world";
    }
    {
      name = "plain scalar keeps `: ` after a key";
      input = "description: Use when performing one of the following operations: [commit, push].\n";
      expected.description = "Use when performing one of the following operations: [commit, push].";
    }
    {
      name = "plain scalar trims spaces";
      input = "a:   spaced out   \n";
      expected.a = "spaced out";
    }
    {
      name = "trailing comment after plain scalar";
      input = "a: hello # note\n";
      expected.a = "hello";
    }
    {
      name = "hash without a space before it is text";
      input = "a: C#sharp\n";
      expected.a = "C#sharp";
    }
    {
      name = "double-quoted scalar with JSON escapes";
      input = ''
        a: "say \"hi\" \\ \n \u00e9 # not a comment"
      '';
      expected.a = "say \"hi\" \\ \n é # not a comment";
    }
    {
      name = "double-quoted scalar with a trailing comment";
      input = ''
        a: "x: y"  # note
      '';
      expected.a = "x: y";
    }
    {
      name = "double-quoted scalar keeps a tab";
      input = "a: \"x\ty\"\n";
      expected.a = "x\ty";
    }
    {
      name = "single-quoted scalar";
      input = "a: 'it''s # not a comment' # comment\n";
      expected.a = "it's # not a comment";
    }
    {
      name = "quoted scalars stay strings";
      input = ''
        a: "true"
        b: '42'
      '';
      expected = {
        a = "true";
        b = "42";
      };
    }
    {
      name = "booleans and null";
      input = ''
        a: true
        b: False
        c: TRUE
        d: null
        e: ~
        f: Null
        g:
        h: # only a comment
      '';
      expected = {
        a = true;
        b = false;
        c = true;
        d = null;
        e = null;
        f = null;
        g = null;
        h = null;
      };
    }
    {
      name = "integers";
      input = ''
        a: 42
        b: -7
        c: +3
        d: 007
        e: 0
      '';
      expected = {
        a = 42;
        b = -7;
        c = 3;
        d = 7;
        e = 0;
      };
    }
    {
      name = "floats";
      input = ''
        a: 1.5
        b: -0.25
        c: .5
        d: 1e3
        e: 2.5E-2
        f: 1.
      '';
      expected = {
        a = 1.5;
        b = -0.25;
        c = 0.5;
        d = 1000.0;
        e = 0.025;
        f = 1.0;
      };
    }
    {
      name = "number types";
      input = ''
        a: 1
        b: 1.0
        c: 1e3
        d: "1"
      '';
      view = lib.mapAttrs (_: builtins.typeOf);
      expected = {
        a = "int";
        b = "float";
        c = "float";
        d = "string";
      };
    }
    {
      name = "text that only looks typed stays a string";
      input = ''
        a: yes
        b: on
        c: 1.2.3
        d: 12abc
        e: true story
        f: 0x
        g: -1x
      '';
      expected = {
        a = "yes";
        b = "on";
        c = "1.2.3";
        d = "12abc";
        e = "true story";
        f = "0x";
        g = "-1x";
      };
    }
    {
      name = "nested mappings with two-space indent";
      input = ''
        a:
          b: 1
          c:
            d: x
        e: y
      '';
      expected = {
        a = {
          b = 1;
          c.d = "x";
        };
        e = "y";
      };
    }
    {
      name = "nested mappings with four-space indent";
      input = ''
        a:
            b:
                c: 1
            d: 2
      '';
      expected.a = {
        b.c = 1;
        d = 2;
      };
    }
    {
      name = "indented sequence";
      input = ''
        tools:
          - Read
          - Write # comment
          - 3
      '';
      expected.tools = [
        "Read"
        "Write"
        3
      ];
    }
    {
      name = "sequence at the same indent as its key";
      input = ''
        tools:
        - Read
        - Write
        other: x
      '';
      expected = {
        tools = [
          "Read"
          "Write"
        ];
        other = "x";
      };
    }
    {
      name = "sequence of mappings";
      input = ''
        hooks:
          - name: a
            tags:
            - x
            - y
          -   name: b
              on: true
          -
            name: c
          -
      '';
      expected.hooks = [
        {
          name = "a";
          tags = [
            "x"
            "y"
          ];
        }
        {
          name = "b";
          on = true;
        }
        { name = "c"; }
        null
      ];
    }
    {
      name = "sequence item mapping with an empty value";
      input = ''
        a:
        - b:
        - c
      '';
      expected.a = [
        { b = null; }
        "c"
      ];
    }
    {
      name = "literal block scalar";
      input = ''
        a: |
          line one
            indented
          # not a comment

          line four
        b: x
      '';
      expected = {
        a = "line one\n  indented\n# not a comment\n\nline four\n";
        b = "x";
      };
    }
    {
      name = "literal block scalar chomping";
      input = ''
        clip: |
          text

        strip: |-
          text

        keep: |+
          text


        last: x
      '';
      expected = {
        clip = "text\n";
        strip = "text";
        keep = "text\n\n\n";
        last = "x";
      };
    }
    {
      name = "folded block scalar";
      input = ''
        a: >
          one
          two

          three
            more
          four
        b: >-
          x
          y
        c: >+ # comment
          z

      '';
      expected = {
        a = "one two\nthree\n  more\nfour\n";
        b = "x y";
        c = "z\n\n";
      };
    }
    {
      name = "block scalar at the end of the frontmatter";
      input = "a: |\n  x\n  y\n";
      expected.a = "x\ny\n";
    }
    {
      name = "empty block scalar";
      input = ''
        a: |
        b: >-
        c: x
      '';
      expected = {
        a = "";
        b = "";
        c = "x";
      };
    }
    {
      name = "block scalar as a sequence item";
      input = ''
        a:
          - |
            x
          - y
      '';
      expected.a = [
        "x\n"
        "y"
      ];
    }
    {
      name = "flow sequence of scalars";
      input = ''
        a: [Read, "Write, Edit", 'it'''s', 1, true, null, x y]  # comment
        b: []
        c: [ a , b, ]
      '';
      expected = {
        a = [
          "Read"
          "Write, Edit"
          "it's"
          1
          true
          null
          "x y"
        ];
        b = [ ];
        c = [
          "a"
          "b"
        ];
      };
    }
    {
      name = "comments and blank lines";
      input = ''
        # leading comment

        a:
          # inside a mapping
          b: 1

            # indented comment
          c: 2
        # trailing comment
      '';
      expected.a = {
        b = 1;
        c = 2;
      };
    }
    {
      name = "empty frontmatter";
      input = "";
      expected = { };
    }
    {
      name = "mermaid-skill frontmatter";
      input = ''
        name: mermaid
        description: Generate Mermaid diagrams from a description, choosing the diagram type and following its syntax reference.
        allowed-tools: Read Write Edit
        metadata:
          argument-hint: "[diagram type] <description>"
          version: "1.0.0"
      '';
      expected = {
        name = "mermaid";
        description = "Generate Mermaid diagrams from a description, choosing the diagram type and following its syntax reference.";
        allowed-tools = "Read Write Edit";
        metadata = {
          argument-hint = "[diagram type] <description>";
          version = "1.0.0";
        };
      };
    }
    {
      name = "multi-line description block";
      input = ''
        name: sample
        description: |
          Use when the user asks for a sample.
          Not for real data.
        license: MIT
      '';
      expected = {
        name = "sample";
        description = "Use when the user asks for a sample.\nNot for real data.\n";
        license = "MIT";
      };
    }
  ];

  # { name; input; } or { name; text; }: frontmatter lines, or a whole file, that must
  # fail to parse.
  rejects = [
    {
      name = "tab indentation";
      input = "a:\n\tb: 1\n";
    }
    {
      name = "tab after spaces in indentation";
      input = "a:\n  \tb: 1\n";
    }
    {
      name = "anchor";
      input = "a: &x 1\n";
    }
    {
      name = "alias";
      input = "a: *x\n";
    }
    {
      name = "tag";
      input = "a: !!str 1\n";
    }
    {
      name = "tag in a sequence";
      input = "a:\n  - !t x\n";
    }
    {
      name = "merge key";
      input = "<<: *x\n";
    }
    {
      name = "flow mapping";
      input = "a: {b: 1}\n";
    }
    {
      name = "flow mapping in a flow sequence";
      input = "a: [{b: 1}]\n";
    }
    {
      name = "nested flow sequence";
      input = "a: [[1]]\n";
    }
    {
      name = "mapping in a flow sequence";
      input = "a: [b: 1]\n";
    }
    {
      name = "comment in a flow sequence";
      input = "a: [x # c, y]\n";
    }
    {
      name = "unterminated flow sequence";
      input = "a: [x, y\n";
    }
    {
      name = "empty flow sequence item";
      input = "a: [x,, y]\n";
    }
    {
      name = "text after a flow sequence";
      input = "a: [x] y\n";
    }
    {
      name = "second document";
      input = "a: 1\n--- # next\nb: 2\n";
    }
    {
      name = "document end marker";
      input = "a: 1\n...\n";
    }
    {
      name = "directive";
      input = "%YAML 1.2\na: 1\n";
    }
    {
      name = "duplicate key";
      input = "a: 1\nb: 2\na: 3\n";
    }
    {
      name = "duplicate nested key";
      input = "a:\n  b: 1\n  b: 2\n";
    }
    {
      name = "mapping dedented to a new column";
      input = "a:\n    b: 1\n  c: 2\n";
    }
    {
      name = "mapping indented further";
      input = "a:\n  b: 1\n    c: 2\n";
    }
    {
      name = "sequence indented further";
      input = "a:\n  - x\n   - y\n";
    }
    {
      name = "key after an indented sequence";
      input = "a:\n  - x\n  b: 1\n";
    }
    {
      name = "sequence item after a mapping entry";
      input = "a: 1\n- x\n";
    }
    {
      name = "indented top level";
      input = "  a: 1\n";
    }
    {
      name = "top-level sequence";
      input = "- a\n";
    }
    {
      name = "multi-line plain scalar";
      input = "a: first\n  second\n";
    }
    {
      name = "plain scalar on the line after its key";
      input = "a:\n  text\n";
    }
    {
      name = "multi-line double-quoted scalar";
      input = "a: \"first\n  second\"\n";
    }
    {
      name = "unterminated single-quoted scalar";
      input = "a: 'x\n";
    }
    {
      name = "escape JSON lacks";
      input = ''
        a: "\x41"
      '';
    }
    {
      name = "text after a quoted scalar";
      input = ''
        a: "x" y
      '';
    }
    {
      name = "quoted key";
      input = ''
        "a": 1
      '';
    }
    {
      name = "complex key";
      input = "? a\n: 1\n";
    }
    {
      name = "key without a space after the colon";
      input = "a:1\n";
    }
    {
      name = "key with spaces in a sequence item";
      input = "a:\n  - b c: 1\n";
    }
    {
      name = "nested sequence on one line";
      input = "a:\n  - - x\n";
    }
    {
      name = "sequence entry as a value";
      input = "a: - x\n";
    }
    {
      name = "block scalar indentation indicator";
      input = "a: |2\n  x\n";
    }
    {
      name = "text after a block scalar header";
      input = "a: | x\n";
    }
    {
      name = "block scalar with a long leading empty line";
      input = "a: |\n      \n  x\n";
    }
    {
      name = "hexadecimal integer";
      input = "a: 0x1F\n";
    }
    {
      name = "octal integer";
      input = "a: 0o17\n";
    }
    {
      name = "infinity";
      input = "a: .inf\n";
    }
    {
      name = "not a number";
      input = "a: .NaN\n";
    }
    {
      name = "integer too large";
      input = "a: 1234567890123456789012\n";
    }
    {
      name = "reserved indicator";
      input = "a: @x\n";
    }
    {
      name = "no opening line";
      text = "a: 1\n---\nBody\n";
    }
    {
      name = "no closing line";
      text = "---\na: 1\nBody\n";
    }
  ];

  # { name; input; }: frontmatter with `name` and `description` that, rendered by
  # render-markdown.nix and parsed again, gives the same fields with strings folded.
  roundTrips = [
    {
      name = "mermaid-skill frontmatter";
      input = ''
        name: mermaid
        description: Generate Mermaid diagrams.
        allowed-tools: Read Write Edit
        metadata:
          argument-hint: "[diagram type] <description>"
      '';
    }
    {
      name = "multi-line description";
      input = ''
        name: sample
        description: >
          Use when the user asks
          for a sample.

          Not for real data.
      '';
    }
    {
      name = "typed values";
      input = ''
        name: sample
        description: x
        a: true
        b: null
        c: 42
        d: -1.5
        e: 1e20
        f: []
      '';
    }
    {
      name = "strings that need quoting";
      input = ''
        name: sample
        description: "a: b"
        a: "True"
        b: "yes"
        c: "123"
        d: "x # y"
        e: "'q'"
        f: "-dash"
        g: "trailing "
        h: ""
        i: "~"
      '';
    }
    {
      name = "nested blocks";
      input = ''
        name: sample
        description: x
        hooks:
        - name: a
          tags: [x, "y z"]
        - [1, 2]
        meta:
          deep:
            deeper: |
              two
              lines
      '';
    }
  ];

  roundTrip =
    input:
    let
      front = (parse (document input)).front;
      rendered = md.renderFile {
        label = "test:";
        file = "SKILL.md";
        inherit (front) name;
        source = document input;
      };
      again = parse rendered.text;
    in
    {
      front = again.front == md.foldAll front;
      body = again.body == "Body\n";
    };

  # renderFile's checks, which use the parsed frontmatter.
  renderRejects = {
    "missing description" = md.renderFile {
      label = "test:";
      file = "SKILL.md";
      name = "a";
      source = document "name: a\n";
    };
    "name mismatch" = md.renderFile {
      label = "test:";
      file = "SKILL.md";
      name = "b";
      source = document "name: a\ndescription: x\n";
    };
    "replaced name" = md.renderFile {
      label = "test:";
      file = "SKILL.md";
      name = "a";
      source = document "name: a\ndescription: x\n";
      frontmatter.name = "b";
    };
  };
in
lib.runTests (
  builtins.listToAttrs (
    map (t: {
      name = "test parses ${t.name}";
      value = {
        expr = evaluated ((t.view or (v: v)) (parse (document t.input)).front);
        inherit (t) expected;
      };
    }) parses
    ++ map (t: {
      name = "test rejects ${t.name}";
      value = {
        expr = throws (parse (t.text or (document t.input))).front;
        expected = true;
      };
    }) rejects
    ++ map (t: {
      name = "test round-trips ${t.name}";
      value = {
        expr = evaluated (roundTrip t.input);
        expected = {
          front = true;
          body = true;
        };
      };
    }) roundTrips
    ++ lib.mapAttrsToList (name: v: {
      name = "test renderFile rejects ${name}";
      value = {
        expr = throws v.text;
        expected = true;
      };
    }) renderRejects
  )
)

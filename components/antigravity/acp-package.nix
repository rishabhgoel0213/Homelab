{
  callPackage,
  python3,
  runCommand,
  writeShellScript,
  cli ? callPackage ./package.nix { },
}:
let
  # T3 probes the CLI and invokes 'agy acp' with its own profile arguments.
  launcher = writeShellScript "agy" ''
    exec ${python3}/bin/python3 ${./acp-wrapper.py} ${cli}/bin/agy "$@"
  '';
in
runCommand "antigravity-acp-${cli.version}" { } ''
  install -Dm755 ${launcher} "$out/bin/agy"
  export HOME="$TMPDIR"
  test "$("$out/bin/agy" --version)" = "${cli.version}"
  "$out/bin/agy" acp --help > /dev/null
''

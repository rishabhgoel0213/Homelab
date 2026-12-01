{
  stdenvNoCC,
  fetchurl,
  autoPatchelfHook,
  makeWrapper,
  lib,
  directProxy ? null,
  target ? "linux-x64",
}:
let
  release = import ./release.nix;
  mac = target == "darwin-arm64";
in
stdenvNoCC.mkDerivation {
  pname = if mac then "antigravity-cli-darwin" else "antigravity-cli";
  inherit (release) version;
  src = fetchurl {
    url = if mac then release.macUrl else release.linuxUrl;
    hash = if mac then release.macHash else release.linuxHash;
  };
  # The archive holds a single top-level `antigravity` executable.
  unpackPhase = ''
    tar -xzf "$src" antigravity
  '';
  dontBuild = true;
  dontStrip = true;
  # Keep Google's Developer ID signature intact on the Mac binary.
  dontFixup = mac;
  nativeBuildInputs =
    lib.optionals (!mac) [ autoPatchelfHook ]
    ++ lib.optionals (!mac && directProxy != null) [ makeWrapper ];
  installPhase = ''
    install -Dm755 antigravity "$out/bin/agy"
    echo '{"version":"${release.version}","target":"${target}"}' > "$out/antigravity-package.json"
  '';
  postFixup = lib.optionalString (!mac && directProxy != null) ''
    wrapProgram "$out/bin/agy" --set HTTPS_PROXY ${lib.escapeShellArg directProxy} --set https_proxy ${lib.escapeShellArg directProxy}
  '';
  doInstallCheck = !mac;
  installCheckPhase = ''
    test "$(HOME="$TMPDIR" "$out/bin/agy" --version)" = "${release.version}"
  '';
}

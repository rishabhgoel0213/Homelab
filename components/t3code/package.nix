{
  autoPatchelfHook,
  fetchurl,
  lib,
  makeWrapper,
  musl,
  python3,
  nodejs,
  stdenv,
  vulkan-loader,
  target ? "linux-x64",
}:

let
  version = "0.1.18-nightly.20261225.6774";
  linuxHash = "sha256-i6F71X5H4V8pImwoGrr88UDzRQglIPqfLPK66iNwbF8=";
  macHash = "sha256-KihIShGIHhuMT8odoBxdckWWZsWMuu+6AfNzXVEYXqA=";
  mobileApkName = "t3code-android-internal-2.6.3-879.apk";
  mobileApkHash = "sha256-lVo5hRP2RS/t159RCSwnm6gfeQ+c7obyOo6Hyiuzkaw=";
  # The host cloudflared predates T3 Connect's minimum (2026.10.3).
  relayClient = fetchurl {
    url = "https://github.com/cloudflare/cloudflared/releases/download/2026.12.2/cloudflared-linux-amd64";
    hash = "sha256-9qKJavuXPmc+0DItRXv4WkYBz5OV+Tb8auH3vdCyrRA=";
    executable = true;
  };
  mac = target == "darwin-arm64";
in
stdenv.mkDerivation {
  pname = if mac then "t3code-darwin" else "t3code";
  inherit version;
  src = fetchurl {
    url = "https://github.com/pingdotgg/t3code/releases/download/v${version}/t3-${version}-${target}.tar.gz";
    hash = if mac then macHash else linuxHash;
  };
  nativeBuildInputs = lib.optionals (!mac) [
    autoPatchelfHook
    makeWrapper
  ];
  buildInputs = lib.optionals (!mac) [
    stdenv.cc.cc.lib
    musl
    vulkan-loader
  ];
  dontBuild = true;
  dontAutoPatchelf = true;
  # The Bun executable contains its bundled JavaScript payload and macOS code signature.
  dontStrip = true;
  dontFixup = mac;
  installPhase = ''
    runHook preInstall
    mkdir -p "$out/bin" "$out/libexec/t3code"
    cp -R . "$out/libexec/t3code/"
    ${
      if mac then
        ''
          chmod -R a+rX "$out/libexec/t3code"
          ln -s ../libexec/t3code/t3 "$out/bin/t3"
          ln -s t3 "$out/bin/t3code"
          echo '{"version":"${version}","target":"${target}"}' > "$out/t3code-package.json"
        ''
      else
        ''
          client="$out/libexec/t3code/client"
          ${python3}/bin/python3 ${./frontend}/patch.py "$client"
          ${nodejs}/bin/node --input-type=module --check < "$client"/assets/HomelabChat-*.js
          autoPatchelf "$out/libexec/t3code"
          makeWrapper "$out/libexec/t3code/t3" "$out/bin/t3" --set T3CODE_CLOUDFLARED_PATH "${relayClient}"
          ln -s t3 "$out/bin/t3code"
        ''
    }
    runHook postInstall
  '';
  doInstallCheck = !mac;
  installCheckPhase = ''
    test "$("$out/bin/t3" --version)" = "t3 v${version}"
  '';
  passthru = {
    inherit mobileApkName mobileApkHash;
    mobileApk = fetchurl {
      url = "https://github.com/pingdotgg/t3code/releases/download/v${version}/${mobileApkName}";
      hash = mobileApkHash;
    };
  };
  meta = {
    description = "Official T3 Code nightly server and web UI";
    homepage = "https://github.com/pingdotgg/t3code";
    license = lib.licenses.mit;
    mainProgram = "t3";
    platforms = [
      "x86_64-linux"
      "aarch64-darwin"
    ];
  };
}

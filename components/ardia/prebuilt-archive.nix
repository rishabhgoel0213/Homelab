{
  fetchurl,
  lib,
  stdenvNoCC,
}:

let
  version = "0.2.49";
in
stdenvNoCC.mkDerivation {
  pname = "ardia-prebuilt-archive";
  inherit version;

  src = fetchurl {
    url = "https://github.com/ardia-browser/ardia/releases/download/v${version}/Ardia-${version}.dmg";
    hash = "sha256-prKsZuTaZuz3Rzrb7WuwDgHkOI+Qjg4RnZfIpCiiutw=";
  };

  dontUnpack = true;
  dontFixup = true;

  installPhase = ''
    runHook preInstall

    mkdir -p "$out/share/ardia"
    cp "$src" "$out/share/ardia/Ardia-${version}.dmg"

    runHook postInstall
  '';

  meta = {
    description = "Pinned upstream Ardia browser disk image for native macOS extraction";
    homepage = "https://ardia.dev";
    license = lib.licenses.gpl3Only;
    platforms = lib.platforms.linux;
  };
}

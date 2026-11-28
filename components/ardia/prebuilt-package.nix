{
  archive,
  lib,
  stdenvNoCC,
}:

let
  version = "0.2.49";
in
stdenvNoCC.mkDerivation {
  pname = "ardia-prebuilt";
  inherit version;

  dontUnpack = true;
  dontFixup = true;

  installPhase = ''
    runHook preInstall

    export HOME="$TMPDIR/home"
    mkdir -p "$HOME" mount "$out/Applications"

    mounted=0
    cleanup_mount() {
      if [[ "$mounted" -eq 1 ]]; then
        /usr/bin/hdiutil detach "$TMPDIR/mount" >/dev/null || true
      fi
    }
    trap cleanup_mount EXIT

    /usr/bin/hdiutil attach -nobrowse -readonly \
      -mountpoint "$TMPDIR/mount" \
      "${archive}/share/ardia/Ardia-${version}.dmg" \
      >/dev/null
    mounted=1

    # Copying the .app directory itself can add com.apple.macl to the output
    # bundle on macOS, which prevents Nix from normalizing its permissions.
    # Create the bundle directory first and copy only its contents.
    mkdir "$out/Applications/Ardia.app"
    /usr/bin/ditto --noextattr --noqtn \
      "$TMPDIR/mount/Ardia.app/Contents" "$out/Applications/Ardia.app/Contents"
    /usr/bin/hdiutil detach "$TMPDIR/mount" >/dev/null
    mounted=0

    /usr/bin/xattr -cr "$out/Applications/Ardia.app"
    /usr/bin/codesign --verify --deep --strict \
      "$out/Applications/Ardia.app"

    runHook postInstall
  '';

  meta = {
    description = "Pinned upstream Ardia browser bundle with its vendor signature preserved";
    homepage = "https://ardia.dev";
    license = lib.licenses.gpl3Only;
    platforms = [ "aarch64-darwin" ];
  };
}

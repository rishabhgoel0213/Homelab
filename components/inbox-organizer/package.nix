{ pkgs, unstablePkgs }:

let
  source = pkgs.lib.cleanSource ./.;
  llamaCpp = unstablePkgs.llama-cpp;

  jevScoreV2Src = pkgs.fetchurl {
    url = "https://huggingface.co/chaoliangUNSW/Jev-Style-2B-Decision-v4-GGUF/resolve/9111d5d232d21d52593c4c10f1e8cfa6561669f6/jev_score_v2.cpp";
    hash = "sha256-fTrAuiG1RRruP/8XnSuEUaWpncwt8FQlKXgIp6TIQTs=";
  };

  jevScoreV2 = pkgs.stdenv.mkDerivation {
    pname = "jev-score-v2";
    version = "2b-v4-9111d5d";
    dontUnpack = true;
    nativeBuildInputs = [ pkgs.python3 ];
    buildInputs = [
      llamaCpp
      llamaCpp.dev
      pkgs.nlohmann_json
    ];
    buildPhase = ''
      install -m644 ${jevScoreV2Src} jev_score_v2.cpp
      python3 - "${llamaCpp}/bin" <<'PY'
      import sys
      bindir = sys.argv[1]
      with open("jev_score_v2.cpp", "r", encoding="utf-8") as f:
          src = f.read()
      if '#include "ggml-backend.h"' not in src:
          src = '#include "ggml-backend.h"\n' + src
      src = src.replace(
          "llama_backend_init();",
          f'ggml_backend_load_all_from_path("{bindir}");\n    llama_backend_init();',
          1,
      )
      with open("jev_score_v2.cpp", "w", encoding="utf-8") as f:
          f.write(src)
      PY
      $CXX -std=c++17 -O2 -Wall -Wno-unused-function \
        -I"${llamaCpp.dev}/include" \
        -I"${pkgs.nlohmann_json}/include" \
        jev_score_v2.cpp \
        -o jev-score-v2 \
        -L"${llamaCpp}/lib" -lllama -lggml -lggml-base \
        -Wl,-rpath,"${llamaCpp}/lib"
    '';
    installPhase = ''
      install -Dm755 jev-score-v2 $out/bin/jev-score-v2
    '';
  };

  pythonEnv = pkgs.python3.withPackages (
    ps: with ps; [
      huggingface-hub
      numpy
      tokenizers
      zstandard
    ]
  );

  cli = pkgs.writeShellApplication {
    name = "inbox-organizer";
    runtimeInputs = [
      jevScoreV2
      pythonEnv
    ];
    text = ''
      export JEV_SCORE_V2_BIN="${jevScoreV2}/bin/jev-score-v2"
      export PYTHONDONTWRITEBYTECODE=1
      exec "${pythonEnv}/bin/python" "${source}/inbox_organizer.py" "$@"
    '';
  };
in
{
  inherit cli jevScoreV2 pythonEnv;
}

{
  lib,
  beamPackages,
  cmake,
  extend,
  lexbor,
  fetchFromGitHub,
  oniguruma,
  overrides ? (x: y: { }),
  overrideFenixOverlay ? null,
  rustlerPrecompiledOverrides ? { },
  stdenv,
  pkg-config,
  sqlite,
  vips,
  writeText,
}:

let
  buildMix = lib.makeOverridable beamPackages.buildMix;
  buildRebar3 = lib.makeOverridable beamPackages.buildRebar3;

  workarounds = {
    portCompiler = _unusedArgs: old: {
      buildPlugins = [ beamPackages.pc ];
    };

    rustlerPrecompiled =
      {
        toolchain ? null,
        buildInputs ? [ ],
        nativeBuildInputs ? [ ],
        env ? { },
        ...
      }:
      old:
      let
        extendedPkgs = extend fenixOverlay;
        fenixOverlay =
          if overrideFenixOverlay == null then
            import "${
              fetchTarball {
                url = "https://github.com/nix-community/fenix/archive/6399553b7a300c77e7f07342904eb696a5b6bf9d.tar.gz";
                sha256 = "sha256-C6tT7K1Lx6VsYw1BY5S3OavtapUvEnDQtmQB5DSgbCc=";
              }
            }/overlay.nix"
          else
            overrideFenixOverlay;
        nativeDir = "${old.src}/native/${with builtins; head (attrNames (readDir "${old.src}/native"))}";
        fenix =
          if toolchain == null then
            extendedPkgs.fenix.stable
          else
            extendedPkgs.fenix.fromToolchainName toolchain;
        native =
          (
            (extendedPkgs.makeRustPlatform {
              inherit (fenix) cargo rustc;
            }).buildRustPackage
              {
                inherit env buildInputs;
                pname = "${old.beamModuleName}-native";
                version = old.version;
                src = nativeDir;
                cargoLock = {
                  lockFile = "${nativeDir}/Cargo.lock";
                };
                nativeBuildInputs = [ extendedPkgs.cmake ] ++ nativeBuildInputs;
                doCheck = false;
              }
          ).overrideAttrs
            rustlerPrecompiledOverrides.${old.beamModuleName} or { };

      in
      {
        nativeBuildInputs = [ extendedPkgs.cargo ];

        env.RUSTLER_PRECOMPILED_FORCE_BUILD_ALL = "true";
        env.RUSTLER_PRECOMPILED_GLOBAL_CACHE_PATH = "unused-but-required";

        preConfigure = ''
          mkdir -p priv/native
          for lib in ${native}/lib/*
          do
            dest="$(basename "$lib")"
            if [[ "''${dest##*.}" = "dylib" ]]
            then
              dest="''${dest%.dylib}.so"
            fi
            dest="''${dest#lib}"
            ln -s "$lib" "priv/native/$dest"
          done
        '';

        preBuild = ''
          suggestion() {
            echo "***********************************************"
            echo "                 deps_nix                      "
            echo
            echo " Rust dependency build failed.                 "
            echo
            echo " If you saw network errors, you might need     "
            echo " to disable compilation on the appropriate     "
            echo " RustlerPrecompiled module in your             "
            echo " application config.                           "
            echo
            echo " We think you need this:                       "
            echo
            echo -n " "
            grep -Rl 'use RustlerPrecompiled' lib \
              | xargs grep 'defmodule' \
              | sed 's/defmodule \(.*\) do/config :${old.beamModuleName}, \1, skip_compilation?: true/'
            echo "***********************************************"
            exit 1
          }
          trap suggestion ERR
        '';
      };

    elixirMake = _unusedArgs: old: {
      preConfigure = ''
        export ELIXIR_MAKE_CACHE_DIR="$TEMPDIR/elixir_make_cache"
      '';
    };

    lazyHtml = _unusedArgs: old: {
      preConfigure = ''
        export ELIXIR_MAKE_CACHE_DIR="$TEMPDIR/elixir_make_cache"
      '';

      postPatch = ''
        substituteInPlace mix.exs \
          --replace-fail "Fine.include_dir()" '"${packages.fine}/src/c_include"' \
          --replace-fail '@lexbor_git_sha "244b84956a6dc7eec293781d051354f351274c46"' '@lexbor_git_sha ""'
      '';

      preBuild = ''
        install -Dm644           -t _build/c/third_party/lexbor/$LEXBOR_GIT_SHA/build           ${lexbor}/lib/liblexbor_static.a
      '';
    };
  };

  defaultOverrides = (
    final: prev:

    let
      apps = {
        crc32cer = [
          {
            name = "portCompiler";
          }
        ];
        explorer = [
          {
            name = "rustlerPrecompiled";
            toolchain = {
              name = "nightly-2025-06-23";
              sha256 = "sha256-UAoZcxg3iWtS+2n8TFNfANFt/GmkuOMDf7QAE0fRxeA=";
            };
          }
        ];
        snappyer = [
          {
            name = "portCompiler";
          }
        ];
      };

      applyOverrides =
        appName: drv:
        let
          allOverridesForApp = builtins.foldl' (
            acc: workaround: acc // (workarounds.${workaround.name} workaround) drv
          ) { } apps.${appName};

        in
        if builtins.hasAttr appName apps then drv.override allOverridesForApp else drv;

    in
    builtins.mapAttrs applyOverrides prev
  );

  self = packages // (defaultOverrides self packages) // (overrides self packages);

  packages =
    with beamPackages;
    with self;
    {

      bandit =
        let
          version = "1.15.0";
          drv = buildMix {
            inherit version;
            name = "bandit";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "bandit";
              sha256 = "e3b29c4a5107f4bf7dfaa263c50b9b97ddcc132622197c110e2e10a921641c44";
            };

            beamDeps = [
              hpax
              plug
              telemetry
              thousand_island
              websock
            ];
          };
        in
        drv;

      castle =
        let
          version = "0.3.1";
          drv = buildMix {
            inherit version;
            name = "castle";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "castle";
              sha256 = "3ee9ca04b069280ab4197fe753562958729c83b3aa08125255116a989e133835";
            };

            beamDeps = [
              forecastle
            ];
          };
        in
        drv;

      castore =
        let
          version = "1.0.22";
          drv = buildMix {
            inherit version;
            name = "castore";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "castore";
              sha256 = "c2a4d42723b4affbc1c3e15d8f6df3f7d8f1f627c84de643383634cce58493d5";
            };
          };
        in
        drv;

      certifi =
        let
          version = "2.19.0";
          drv = buildRebar3 {
            inherit version;
            name = "certifi";

            src = fetchHex {
              inherit version;
              pkg = "certifi";
              sha256 = "7bac57b76eae5c4b576d4a61a4fd083d186ba7f7918ee2c2b42cb02095e366a8";
            };
          };
        in
        drv;

      cowboy =
        let
          version = "2.22.0";
          drv = buildRebar3 {
            inherit version;
            name = "cowboy";

            src = fetchHex {
              inherit version;
              pkg = "cowboy";
              sha256 = "9b4b712f1f0606665a7ff8861ea873c26d19cd5aeb74ebddde2ec2f1976f8537";
            };

            beamDeps = [
              cowlib
              ranch
            ];
          };
        in
        drv;

      cowboy_telemetry =
        let
          version = "0.4.0";
          drv = buildRebar3 {
            inherit version;
            name = "cowboy_telemetry";

            src = fetchHex {
              inherit version;
              pkg = "cowboy_telemetry";
              sha256 = "7d98bac1ee4565d31b62d59f8823dfd8356a169e7fcbb83831b8a5397404c9de";
            };

            beamDeps = [
              cowboy
              telemetry
            ];
          };
        in
        drv;

      cowlib =
        let
          version = "2.23.0";
          drv = buildRebar3 {
            inherit version;
            name = "cowlib";

            src = fetchHex {
              inherit version;
              pkg = "cowlib";
              sha256 = "3faf937a79b7786daac055ac16a281b3136ee5cb890406815d20f7a75302450d";
            };
          };
        in
        drv;

      crontab =
        let
          version = "1.2.1";
          drv = buildMix {
            inherit version;
            name = "crontab";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "crontab";
              sha256 = "ab550a005380d30c05038a1abff66989591e7703b2cc0d83f446a86fab258150";
            };

            beamDeps = [
              ecto
            ];
          };
        in
        drv;

      db_connection =
        let
          version = "2.10.3";
          drv = buildMix {
            inherit version;
            name = "db_connection";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "db_connection";
              sha256 = "ff441940bfd9ef5cced632e0e36d4ac823abeb9cae2767203fb9b4ccd1bd83cb";
            };

            beamDeps = [
              telemetry
            ];
          };
        in
        drv;

      decimal =
        let
          version = "3.2.0";
          drv = buildMix {
            inherit version;
            name = "decimal";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "decimal";
              sha256 = "190bca80580ce61aa69bb0eacadd7677710205c770225c2c2c07e32a5c31b234";
            };
          };
        in
        drv;

      delta_crdt =
        let
          version = "0.6.5";
          drv = buildMix {
            inherit version;
            name = "delta_crdt";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "delta_crdt";
              sha256 = "c6ae23a525d30f96494186dd11bf19ed9ae21d9fe2c1f1b217d492a7cc7294ae";
            };

            beamDeps = [
              merkle_map
              telemetry
            ];
          };
        in
        drv;

      ecto =
        let
          version = "3.15.0";
          drv = buildMix {
            inherit version;
            name = "ecto";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "ecto";
              sha256 = "96b5880c69c37e842e0f7ab2dfdc971c60b80a499da8a7b335bd00d09cf74bb9";
            };

            beamDeps = [
              decimal
              jason
              telemetry
            ];
          };
        in
        drv;

      ecto_sql =
        let
          version = "3.15.0";
          drv = buildMix {
            inherit version;
            name = "ecto_sql";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "ecto_sql";
              sha256 = "8f9a72453df35a68a94b1dbc3666da392197accd5c9008f5e3dcb2b15707098d";
            };

            beamDeps = [
              db_connection
              decimal
              ecto
              postgrex
              telemetry
            ];
          };
        in
        drv;

      finch =
        let
          version = "0.25.0";
          drv = buildMix {
            inherit version;
            name = "finch";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "finch";
              sha256 = "9fd9a2c47a9033f4d70fad6e7d656948c08bc6652699de20e609a5917c0bb0a5";
            };

            beamDeps = [
              mime
              mint
              nimble_options
              nimble_pool
              telemetry
            ];
          };
        in
        drv;

      floki =
        let
          version = "0.38.5";
          drv = buildMix {
            inherit version;
            name = "floki";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "floki";
              sha256 = "c8c5b04455f01b076cd489fee7dc26b49edf9851ef61146e743f4676114bf6b0";
            };
          };
        in
        drv;

      forecastle =
        let
          version = "0.1.3";
          drv = buildMix {
            inherit version;
            name = "forecastle";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "forecastle";
              sha256 = "07e1ffa79c56f3e0ead59f17c0163a747dafc210ca8f244a7e65a4bfa98dc96d";
            };
          };
        in
        drv;

      gun =
        let
          version = "2.8.0";
          drv = buildRebar3 {
            inherit version;
            name = "gun";

            src = fetchHex {
              inherit version;
              pkg = "gun";
              sha256 = "21a7c716f472fc5bc2c2bbcb2ec74ffa5d20d8073dc712acd054862b0a5176d8";
            };

            beamDeps = [
              cowlib
            ];
          };
        in
        drv;

      horde =
        let
          version = "0.10.0";
          drv = buildMix {
            inherit version;
            name = "horde";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "horde";
              sha256 = "0b51c435cb698cac9bf9c17391dce3ebb1376ae6154c81f077fc61db771b9432";
            };

            beamDeps = [
              delta_crdt
              libring
              telemetry
              telemetry_poller
            ];
          };
        in
        drv;

      hpax =
        let
          version = "1.1.0";
          drv = buildMix {
            inherit version;
            name = "hpax";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "hpax";
              sha256 = "0b8d0f05832f55571d65ac720f79bf8994138ffbb133209dc4685eae0ad456a8";
            };
          };
        in
        drv;

      jason =
        let
          version = "1.4.5";
          drv = buildMix {
            inherit version;
            name = "jason";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "jason";
              sha256 = "b0c823996102bcd0239b3c2444eb00409b72f6a140c1950bc8b457d836b30684";
            };

            beamDeps = [
              decimal
            ];
          };
        in
        drv;

      libcluster =
        let
          version = "3.6.1";
          drv = buildMix {
            inherit version;
            name = "libcluster";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "libcluster";
              sha256 = "31bb432b6393d8f33d8418f9cceaba95709ac6444d0e43b16bc34890c4321557";
            };

            beamDeps = [
              jason
              telemetry
            ];
          };
        in
        drv;

      libcluster_postgres =
        let
          version = "0.2.0";
          drv = buildMix {
            inherit version;
            name = "libcluster_postgres";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "libcluster_postgres";
              sha256 = "ab2e952371c5a0a0fcb263216c7eae2a2267977b3bb3236650daed3054a93edd";
            };

            beamDeps = [
              libcluster
              postgrex
            ];
          };
        in
        drv;

      libring =
        let
          version = "1.8.0";
          drv = buildMix {
            inherit version;
            name = "libring";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "libring";
              sha256 = "481850c8e709e71f8cede8b2bf8e923b19199e2fd493ef6478aea8d009d63497";
            };
          };
        in
        drv;

      logger_json =
        let
          version = "7.0.4";
          drv = buildMix {
            inherit version;
            name = "logger_json";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "logger_json";
              sha256 = "d1369f8094e372db45d50672c3b91e8888bcd695fdc444a37a0734e96717c45c";
            };

            beamDeps = [
              decimal
              ecto
              jason
              plug
              telemetry
            ];
          };
        in
        drv;

      lua =
        let
          version = "0.4.0";
          drv = buildMix {
            inherit version;
            name = "lua";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "lua";
              sha256 = "648e17ab9faa1ab1a788fa58ed608366a7026d0eeaec2f311510c065817c4067";
            };

            beamDeps = [
              luerl
            ];
          };
        in
        drv;

      luerl =
        let
          version = "1.5.1";
          drv = buildRebar3 {
            inherit version;
            name = "luerl";

            src = fetchHex {
              inherit version;
              pkg = "luerl";
              sha256 = "abf88d849baa0d5dca93b245a8688d4de2ee3d588159bb2faf51e15946509390";
            };
          };
        in
        drv;

      merkle_map =
        let
          version = "0.2.2";
          drv = buildMix {
            inherit version;
            name = "merkle_map";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "merkle_map";
              sha256 = "383107f0503f230ac9175e0631647c424efd027e89ea65ab5ea12eeb54257aaf";
            };
          };
        in
        drv;

      mime =
        let
          version = "2.0.7";
          drv = buildMix {
            inherit version;
            name = "mime";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "mime";
              sha256 = "6171188e399ee16023ffc5b76ce445eb6d9672e2e241d2df6050f3c771e80ccd";
            };
          };
        in
        drv;

      mint =
        let
          version = "1.11.0";
          drv = buildMix {
            inherit version;
            name = "mint";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "mint";
              sha256 = "c6279ba2d6aa3a383a1d4cfbe7b59f42e6efd400f58d8e2acfeac48a438693ab";
            };

            beamDeps = [
              castore
              hpax
            ];
          };
        in
        drv;

      nimble_options =
        let
          version = "1.2.0";
          drv = buildMix {
            inherit version;
            name = "nimble_options";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "nimble_options";
              sha256 = "3a784a75ef9e407619c8c9e98239b1acd29216deb737044a8c1063e2671ce6d9";
            };
          };
        in
        drv;

      nimble_parsec =
        let
          version = "1.4.2";
          drv = buildMix {
            inherit version;
            name = "nimble_parsec";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "nimble_parsec";
              sha256 = "4b21398942dda052b403bbe1da991ccd03a053668d147d53fb8c4e0efe09c973";
            };
          };
        in
        drv;

      nimble_pool =
        let
          version = "1.2.0";
          drv = buildMix {
            inherit version;
            name = "nimble_pool";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "nimble_pool";
              sha256 = "bc442e72578c21842589fa8e5886b6175fa5245fdbbad35fc08db277ac2b2c0d";
            };
          };
        in
        drv;

      nostrum =
        let
          version = "0.11.0-dev";
          drv = buildMix {
            inherit version;
            name = "nostrum";
            appConfigPath = ./config;

            src = fetchFromGitHub {
              owner = "dssecret";
              repo = "nostrum";
              rev = "50b2de0019b6597b2145f57686b0bfc1455b19fa";
              hash = "sha256-+WlUGw0KwouV7zy8Iff27Ijo9Rh5EbL93XdnxlIXQUA=";
            };

            beamDeps = [
              jason
              gun
              salchicha
              certifi
              mime
              telemetry
              castle
              sourceror
            ];
          };
        in
        drv;

      oban =
        let
          version = "2.24.2";
          drv = buildMix {
            inherit version;
            name = "oban";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "oban";
              sha256 = "605a3b61d554ab416e0cf462b5ea060f7d19ae3dbf1516ec6b5ee30aeb1a5d0b";
            };

            beamDeps = [
              ecto_sql
              jason
              postgrex
              telemetry
            ];
          };
        in
        drv;

      oban_met =
        let
          version = "1.3.3";
          drv = buildMix {
            inherit version;
            name = "oban_met";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "oban_met";
              sha256 = "ebfb81787c920bbd5a7b88b07e078e3eee2e20d5470c5fa67040462c0a78a7cc";
            };

            beamDeps = [
              oban
            ];
          };
        in
        drv;

      oban_web =
        let
          version = "2.13.2";
          drv = buildMix {
            inherit version;
            name = "oban_web";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "oban_web";
              sha256 = "deb5e4ada588b7ebbd81b67a65a5d5e882b740e57cabe41ae83eec20b7f8c145";
            };

            beamDeps = [
              jason
              oban
              oban_met
              phoenix
              phoenix_html
              phoenix_live_view
              phoenix_pubsub
            ];
          };
        in
        drv;

      octo_fetch =
        let
          version = "0.5.0";
          drv = buildMix {
            inherit version;
            name = "octo_fetch";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "octo_fetch";
              sha256 = "6226cc3c14ca948ee9f25fb0446322e5c288e215da9beba7899b6b5f4cd3ccb0";
            };

            beamDeps = [
              castore
              ssl_verify_fun
            ];
          };
        in
        drv;

      peep =
        let
          version = "4.4.0";
          drv = buildMix {
            inherit version;
            name = "peep";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "peep";
              sha256 = "f289959a9e5fcf92f5a4becaf4dd0df95c58841368f6ad0574b8ea830a7c1453";
            };

            beamDeps = [
              nimble_options
              plug
              telemetry
              telemetry_metrics
            ];
          };
        in
        drv;

      phoenix =
        let
          version = "1.8.18";
          drv = buildMix {
            inherit version;
            name = "phoenix";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "phoenix";
              sha256 = "ca4a627c785835c13c645baa45af645271eb7287eae1e57ea6f53e1fe72858b6";
            };

            beamDeps = [
              bandit
              jason
              phoenix_pubsub
              phoenix_template
              plug
              plug_cowboy
              plug_crypto
              telemetry
              websock_adapter
            ];
          };
        in
        drv;

      phoenix_html =
        let
          version = "4.4.0";
          drv = buildMix {
            inherit version;
            name = "phoenix_html";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "phoenix_html";
              sha256 = "94832038da7ab8f86d4c0d36f7797a269fd06fe611f25c69f55108c075505228";
            };
          };
        in
        drv;

      phoenix_live_view =
        let
          version = "1.2.16";
          drv = buildMix {
            inherit version;
            name = "phoenix_live_view";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "phoenix_live_view";
              sha256 = "791e7a36c8c3288366362f515a2fe52e561a31fcb20ea6e1e8c12e108028ed5d";
            };

            beamDeps = [
              jason
              phoenix
              phoenix_html
              phoenix_template
              plug
              telemetry
            ];
          };
        in
        drv;

      phoenix_pubsub =
        let
          version = "2.4.1";
          drv = buildMix {
            inherit version;
            name = "phoenix_pubsub";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "phoenix_pubsub";
              sha256 = "352fba7a87bf61395b6e97da66944ad9b1bfe5459e5981039f60d68270bd9700";
            };
          };
        in
        drv;

      phoenix_template =
        let
          version = "1.1.0";
          drv = buildMix {
            inherit version;
            name = "phoenix_template";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "phoenix_template";
              sha256 = "eba70070de79b2c3501ef205a74a69f98ab352f3785aa15da9ed161f9fe0fd5d";
            };

            beamDeps = [
              phoenix_html
            ];
          };
        in
        drv;

      plug =
        let
          version = "1.20.5";
          drv = buildMix {
            inherit version;
            name = "plug";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "plug";
              sha256 = "a52c27132d14e7cbbb0aeee2d038cdd74e204a8b3850ef2c16b2bb56369f01d2";
            };

            beamDeps = [
              mime
              plug_crypto
              telemetry
            ];
          };
        in
        drv;

      plug_cowboy =
        let
          version = "2.9.0";
          drv = buildMix {
            inherit version;
            name = "plug_cowboy";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "plug_cowboy";
              sha256 = "2002bafba4f3a45b55a58e68d70211b153a7ed18d37edb1ceb6e96e7a92c422e";
            };

            beamDeps = [
              cowboy
              cowboy_telemetry
              plug
            ];
          };
        in
        drv;

      plug_crypto =
        let
          version = "2.2.1";
          drv = buildMix {
            inherit version;
            name = "plug_crypto";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "plug_crypto";
              sha256 = "4417ccbd8f85e627321cd07d2ab9c4b621f1fd883b9905af241f9b4b780b94b6";
            };
          };
        in
        drv;

      postgrex =
        let
          version = "0.23.0";
          drv = buildMix {
            inherit version;
            name = "postgrex";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "postgrex";
              sha256 = "f001ab3fd56f5ef2b8b3cd4a512005614fcaeccca068ddb29e57d338a7f104ec";
            };

            beamDeps = [
              db_connection
              decimal
              jason
            ];
          };
        in
        drv;

      prom_ex =
        let
          version = "1.12.0";
          drv = buildMix {
            inherit version;
            name = "prom_ex";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "prom_ex";
              sha256 = "6357484941489ba2fee64bb1e9f2a1e86309545304f9e90144e3c10e553c958b";
            };

            beamDeps = [
              ecto
              finch
              jason
              oban
              octo_fetch
              peep
              phoenix
              phoenix_live_view
              plug
              plug_cowboy
              telemetry
              telemetry_metrics
              telemetry_metrics_prometheus_core
              telemetry_poller
            ];
          };
        in
        drv;

      ranch =
        let
          version = "2.5.0";
          drv = buildRebar3 {
            inherit version;
            name = "ranch";

            src = fetchHex {
              inherit version;
              pkg = "ranch";
              sha256 = "5b9f52f3200503d71e214799bbe0e53e3be60c03ed95fb5593c8b930f87c3f35";
            };
          };
        in
        drv;

      salchicha =
        let
          version = "0.5.0";
          drv = buildMix {
            inherit version;
            name = "salchicha";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "salchicha";
              sha256 = "b3e0575cd5a01672d9cefc4ec50bd56662a4d970e2ae39d8de6cf82f09012fc8";
            };
          };
        in
        drv;

      solid =
        let
          version = "0.18.0";
          drv = buildMix {
            inherit version;
            name = "solid";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "solid";
              sha256 = "7704681c11c880308fe1337acf7690083f884076b612d38b7dccb5a1bd016068";
            };

            beamDeps = [
              nimble_parsec
            ];
          };
        in
        drv;

      sourceror =
        let
          version = "1.12.3";
          drv = buildMix {
            inherit version;
            name = "sourceror";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "sourceror";
              sha256 = "d5f2f37099de794840f08c54ae546d7f6e4ea015e397be64aebe4996fa9f7da7";
            };
          };
        in
        drv;

      ssl_verify_fun =
        let
          version = "1.1.9";
          drv = buildMix {
            inherit version;
            name = "ssl_verify_fun";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "ssl_verify_fun";
              sha256 = "19f24ad715ef6255d530b2f0db8b2d2191ae435b6527234e943f523e84ed0895";
            };
          };
        in
        drv;

      telemetry =
        let
          version = "1.4.3";
          drv = buildRebar3 {
            inherit version;
            name = "telemetry";

            src = fetchHex {
              inherit version;
              pkg = "telemetry";
              sha256 = "17a63581cf2e832a238287f5fe6811e8ca1f333249f1376ad653164a3c4770d4";
            };
          };
        in
        drv;

      telemetry_metrics =
        let
          version = "1.2.0";
          drv = buildMix {
            inherit version;
            name = "telemetry_metrics";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "telemetry_metrics";
              sha256 = "71dde12fc29b58b9c77ec17ec319109e5ca848d010fc1965ed4463bba1837c07";
            };

            beamDeps = [
              telemetry
            ];
          };
        in
        drv;

      telemetry_metrics_prometheus_core =
        let
          version = "1.2.1";
          drv = buildMix {
            inherit version;
            name = "telemetry_metrics_prometheus_core";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "telemetry_metrics_prometheus_core";
              sha256 = "5e2c599da4983c4f88a33e9571f1458bf98b0cf6ba930f1dc3a6e8cf45d5afb6";
            };

            beamDeps = [
              telemetry
              telemetry_metrics
            ];
          };
        in
        drv;

      telemetry_poller =
        let
          version = "1.3.0";
          drv = buildRebar3 {
            inherit version;
            name = "telemetry_poller";

            src = fetchHex {
              inherit version;
              pkg = "telemetry_poller";
              sha256 = "51f18bed7128544a50f75897db9974436ea9bfba560420b646af27a9a9b35211";
            };

            beamDeps = [
              telemetry
            ];
          };
        in
        drv;

      thousand_island =
        let
          version = "1.6.0";
          drv = buildMix {
            inherit version;
            name = "thousand_island";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "thousand_island";
              sha256 = "4d4720470f091fc21a1311777c2ac66916c43621bffc068590c9f9bb3cd057a3";
            };

            beamDeps = [
              telemetry
            ];
          };
        in
        drv;

      tornex =
        let
          version = "0.6.2-dev";
          drv = buildMix {
            inherit version;
            name = "tornex";
            appConfigPath = ./config;

            src = fetchFromGitHub {
              owner = "Tornium";
              repo = "Tornex";
              rev = "bc58ce71d88088ddf2a354add947753701682d6b";
              hash = "sha256-5CEv6VUBI3XjuNCwBjqkHdKYdojPQDwKGvujQkybjbs=";
            };

            beamDeps = [
              horde
              finch
              telemetry
              prom_ex
              plug_cowboy
              torngen_elixir_client
              torngen
            ];
          };
        in
        drv;

      torngen =
        let
          version = "0.1.11";
          drv = buildMix {
            inherit version;
            name = "torngen";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "torngen";
              sha256 = "d6c087af5dee1d5951fcee72fddd0dbe92c11485a0b9d047a6ccb0f5ef13f04c";
            };

            beamDeps = [
              plug
            ];
          };
        in
        drv;

      torngen_elixir_client =
        let
          version = "6.10.1";
          drv = buildMix {
            inherit version;
            name = "torngen_elixir_client";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "torngen_elixir_client";
              sha256 = "b25a85fc5515046a9a019684920c48597f4cff4cf6c76eb5b1661bcd4a0bd393";
            };

            beamDeps = [
              torngen
            ];
          };
        in
        drv;

      websock =
        let
          version = "0.5.3";
          drv = buildMix {
            inherit version;
            name = "websock";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "websock";
              sha256 = "6105453d7fac22c712ad66fab1d45abdf049868f253cf719b625151460b8b453";
            };
          };
        in
        drv;

      websock_adapter =
        let
          version = "0.7.2";
          drv = buildMix {
            inherit version;
            name = "websock_adapter";
            appConfigPath = ./config;

            src = fetchHex {
              inherit version;
              pkg = "websock_adapter";
              sha256 = "f9e80710008783864177c81e9d8418d05769ce10a26e9e538f5ed72e283f7358";
            };

            beamDeps = [
              bandit
              plug
              plug_cowboy
              websock
            ];
          };
        in
        drv;

    };
in
self

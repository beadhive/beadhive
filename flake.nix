{
  # The LOCAL-INSTALL toolchain (bh-q160.12). NOT the developer toolchain — macOS development
  # stays on mise + Brewfile, and `just bootstrap` is unchanged. This flake exists for the one
  # job mise did badly: making every dependency reachable BY `bh` on a Linux host nobody is
  # sitting at.
  #
  # WHY: `bh` resolves tools with shutil.which() on the inherited PATH (deps.py :: DEPS, via
  # setup.probe_one).
  # mise installs into its own tree and only reaches PATH once activated, so tools were
  # structurally invisible — measured on a bare Debian 13 host, `bh setup check` found 2 of 4
  # after a SUCCESSFUL `just bootstrap`. Under this flake it finds 4 of 4. A Nix store path is a
  # real binary on PATH; there is no install-vs-activate gap to fall into.
  #
  # Nix itself is installed BY ROOT in multi-user/daemon mode during phase-1 provisioning, in
  # the same root phase that creates bees:8335 and installs OS packages. Everything below then
  # runs unprivileged.
  description = "beadhive local-install toolchain";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  inputs.uv2nix.url = "github:pyproject-nix/uv2nix";
  inputs.uv2nix.inputs.nixpkgs.follows = "nixpkgs";
  inputs.uv2nix.inputs.pyproject-nix.follows = "pyproject-nix";
  inputs.pyproject-nix.url = "github:pyproject-nix/pyproject.nix";
  inputs.pyproject-nix.inputs.nixpkgs.follows = "nixpkgs";
  inputs.pyproject-build-systems.url = "github:pyproject-nix/build-system-pkgs";
  inputs.pyproject-build-systems.inputs.nixpkgs.follows = "nixpkgs";
  inputs.pyproject-build-systems.inputs.pyproject-nix.follows = "pyproject-nix";
  inputs.pyproject-build-systems.inputs.uv2nix.follows = "uv2nix";

  outputs = { self, nixpkgs, uv2nix, pyproject-nix, pyproject-build-systems }:
    let
      # aarch64-darwin is SUPPORTED for local-install as of 2026-08-06 (bh-vmdq.1, amending
      # ADR Decision 5 / bh-q160.12, which previously scoped macOS out). macOS DEVELOPMENT
      # still stays on mise + Brewfile — Decision 1 is untouched; only the local-install plane
      # moved.
      #
      # x86_64-darwin is ABSENT deliberately: `nix eval` for it fails with "Nixpkgs 26.11 has
      # dropped support for x86_64-darwin" — Intel Macs are gone from nixpkgs-unstable, so
      # listing it would only ever produce an evaluation error. The managed path on macOS is
      # therefore Apple Silicon ONLY.
      #
      # PROVEN STATE, do not assume beyond it: x86_64-linux (beadhive-factory, 2026-08-05 —
      # `bh setup check` 4/4) and aarch64-darwin (macOS 14.5 / Apple Silicon, 2026-08-06 —
      # `nix build .#default` cold in 130s: 155 paths substituted, ONE source build,
      # `beadsRelease`; zero Rust builds, `git-workspace` came from the cache). aarch64-linux
      # EVALUATES and nothing more — in scope for local-install and untested only because no
      # arm64 Linux host was available; treat a first run there as unproven.
      systems = [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ];
      forAll = nixpkgs.lib.genAttrs systems;
      pkgsFor = system: import nixpkgs { inherit system; };
      bhVersion = (builtins.fromTOML (builtins.readFile ./pyproject.toml)).project.version;
      # The runtime graph comes from uv.lock. Build each locked wheel in a sandbox and
      # expose only this project's console scripts from the assembled environment.
      #
      # `extraOverlays` is how `bhNativeFor` swaps the pure wheel for the platform wheel, and
      # `fixVenv` runs after the venv is assembled. `bhFor` (`packages.bh`) passes neither, and
      # keeps the wheel it built (`keepWheel`): that pure wheel is the PyPI one, the reference
      # the `release-measurement` check folds.
      #
      # MEASURED FILES ARE THE WHEEL'S, BYTE FOR BYTE (bh-ppkfrd). A frame's heartbeat reports
      # `installed_release()`, a hash over the installed `beadhive/` files, and HQ looks that
      # digest up in the release catalog, which records the fold of the PyPI wheel
      # (scripts/release-manifest.py). stdenv's fixup runs patchShebangs over the output, which
      # rewrote `#!/bin/sh` in the five guides/setup/scripts/*.sh to a store bash, so a Nix
      # install measured a digest no catalog row carries and session renew refused it under a
      # release_policy grant. The fix is here, never in the measurement: no shebang patching for
      # the beadhive package. Nothing else in it needs it: its console scripts are written
      # with the store interpreter by the installer, and the five scripts are run with `sh`.
      # The `release-measurement` check below fails the build if the two digests diverge again.
      bhWith = { extraOverlays ? [ ], fixVenv ? "", keepWheel ? false }: pkgs:
        let
          workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };
          python = pkgs.python312;
          pythonBase = pkgs.callPackage pyproject-nix.build.packages { inherit python; };
          wheelIdentical = final: prev: {
            beadhive = prev.beadhive.overrideAttrs (old: {
              dontPatchShebangs = true;
            } // pkgs.lib.optionalAttrs keepWheel {
              # pyproject-nix copies the built wheel into a `dist` output when one is declared.
              outputs = [ "out" "dist" ];
            });
          };
          pythonSet = pythonBase.overrideScope (pkgs.lib.composeManyExtensions ([
            pyproject-build-systems.overlays.wheel
            (workspace.mkPyprojectOverlay { sourcePreference = "wheel"; })
            wheelIdentical
          ] ++ extraOverlays));
          venv0 = pythonSet.mkVirtualEnv "beadhive-env" { beadhive = [ "otel" "release-verify" ]; };
          venv = if fixVenv == "" then venv0 else venv0.overrideAttrs
            (old: { postInstall = (old.postInstall or "") + fixVenv; });
          inherit (pkgs.callPackages pyproject-nix.build.util { }) mkApplication;
        in (mkApplication { inherit venv; package = pythonSet.beadhive; }).overrideAttrs (old: {
          # For the `release-measurement` check: the env whose python runs installed_release(),
          # and (with keepWheel) the directory holding the wheel this package installed.
          passthru = (old.passthru or { }) // { beadhiveVenv = venv; }
            // pkgs.lib.optionalAttrs keepWheel { beadhiveWheel = pythonSet.beadhive.dist; };
        });
      bhFor = bhWith { keepWheel = true; };

      # THE RUST `bh` FROM SOURCE (bh-n2g8zj): Cargo.lock through nixpkgs' rustPlatform, whose
      # rustc is the 1.97.1 rust-toolchain.toml pins, so no extra flake input. `-p beadhive`
      # alone, never the workspace, as the release builds it (root Cargo.toml, `precise-builds`).
      # Without the `uv-download` feature: this binary only runs in the wheel channel, which
      # needs no uv. The crate's tests run in the `rust` attest key, not here.
      bhRustFor = pkgs: pkgs.rustPlatform.buildRustPackage {
        pname = "beadhive-shim";
        version = bhVersion;
        src = pkgs.lib.fileset.toSource {
          root = ./.;
          fileset = pkgs.lib.fileset.unions [ ./Cargo.toml ./Cargo.lock ./crates ];
        };
        cargoLock.lockFile = ./Cargo.lock;
        cargoBuildFlags = [ "-p" "beadhive" ];
        doCheck = false;
      };

      # `packages.bh-native` (bh-n2g8zj): the Rust `bh` in the WHEEL CHANNEL
      # (crates/beadhive/src/wheel.rs), the shape a released platform wheel installs:
      #
      # 1. the pure wheel is built as for `packages.bh`, then repacked with the binary by the same
      #    scripts/platform-wheel.py release.yml runs, so beadhive's dist-info RECORD lists
      #    `../../../bin/bh` and the four other entry points stay Python console scripts;
      # 2. the uv2nix venv installs that platform wheel;
      # 3. the venv's `bin/bh` becomes a real file. pyproject.nix links each non-Python file of a
      #    venv's `bin/` into the package's own store path, and the shim resolves its own path
      #    before it looks for the RECORD that owns it: through the link it would land in the
      #    package's store path, with no interpreter beside it, and fall to the standalone
      #    channel (which needs uv). The copy sits beside the venv's `python3.12` and is the file
      #    the venv's RECORD row resolves to. `checks.<system>.bh-native` proves the result
      #    offline and with no uv.
      #
      # Transitional by design: the Python payload it carries shrinks as ports land in Rust.
      #
      # `releaseChannel` is the release-channels ADR Decision 3 stamp (bh-6wfosk.3): `stable` or
      # `latest` writes that one word to `beadhive/RELEASE_CHANNEL` in the installed package,
      # which `install_plane.release_channel` reads (`bh --version --json`, `bh doctor`). Only
      # the channel bundles below pass one; `packages.bh-native` stays unstamped. The Rust shim
      # is the same derivation either way, so a second channel rebuilds only the Python package.
      bhNativeWith = { releaseChannel ? null }: pkgs:
        let
          shim = bhRustFor pkgs;
          python = pkgs.python312;
          pureWheel = "dist/beadhive-${bhVersion}-py3-none-any.whl";
        in
        assert releaseChannel == null || builtins.elem releaseChannel [ "stable" "latest" ];
        bhWith {
          extraOverlays = [ (final: prev: {
            beadhive = prev.beadhive.overrideAttrs (old: {
              postBuild = (old.postBuild or "") + ''
                ${python.interpreter} scripts/platform-wheel.py --wheel ${pureWheel} \
                  --shim ${shim}/bin/bh --target ${pkgs.stdenv.hostPlatform.rust.rustcTarget} \
                  --out dist
                rm ${pureWheel}
              '';
              postInstall = (old.postInstall or "") + pkgs.lib.optionalString (releaseChannel != null) ''
                printf '%s\n' ${releaseChannel} > "$out/${python.sitePackages}/beadhive/RELEASE_CHANNEL"
              '';
            });
          }) ];
          fixVenv = ''
            cp --remove-destination "$(readlink -f "$out/bin/bh")" "$out/bin/bh"
          '';
        } pkgs;
      bhNativeFor = bhNativeWith { };

      # Package the immutable upstream release archives, rather than rebuilding either CLI from
      # source. The version, release commit and GitHub-published archive digests are kept together
      # here so the binary that is qualified is exactly the binary installed.
      #
      # TWO bd RELEASES, ONE PER CHANNEL (bh-evydg6, operator decision 2026-12-17, option A; ADR
      # docs/design/release-channels-adr.md Decision 2). `stable` is promoted by fast-forward from
      # released tags of main and must never take bd 1.4.0, so the bd difference lives in which
      # toolchain a flake output builds, not in which commit is released:
      #
      #   1.3.4  Beads v1.3.4 was cut at 7ef2fd05eb0cd3bdbde051f93cfc14ccf270cdde. It adds no
      #          schema migration over 1.3.0 (both are at schema v66; bh-tc117 qualification). The
      #          `stable` toolchain, and so `default` and `beads` (the unchanged install path of
      #          an existing profile), ship it. It is the 1.3.x refuge for a host whose stores
      #          are not migrated.
      #   1.4.2  Beads v1.4.2 was cut at 581c4b783230bee1a89d4f4818922f19881697cc. A 1.4.x bd
      #          migrates the store schema from v66 to v74 (`bd migrate schema`, one-way: a 1.3.x bd cannot
      #          open a migrated store; the bh-wu4iq3 rehearsal and the runbook in
      #          docs/UPGRADING.md). Only the `latest` toolchain, and the image, ship it.
      #          1.4.1 and 1.4.2 add no migration over 1.4.0 (all are at schema v74, ignored schema
      #          v31), and 1.4.0 and 1.4.2 clients share one server both ways (bh-jwmdl7).
      #
      # bh itself does not compare versions to choose: it refuses a 1.3.x bd by name only on a
      # store already at v74 (bd_floor.require_atomic_claim). The claim floor stays 1.3.0
      # (bd_floor.MIN_ATOMIC_CLAIM_BD). scripts/check-channel-toolchain.py --channel holds each
      # channel's bd to its own range (stable: 1.3.4 up to but excluding 1.4.0; latest: 1.4.0 or
      # newer).
      #
      # PIN BUMP => TRIGGER CANARY (ADR condition 9, bh-p07dv). The hive write guard is shaped by
      # Dolt/bd trigger behaviour measured on exactly these binaries. Moving a bd version here
      # (then `just toolchain-metadata`) fails `just check` only if it leaves the range the canary
      # has been proved on (BH_FENCE_CANARY_DOLT_RANGE / BH_FENCE_CANARY_BD_RANGE, defaults
      # dolt `===2.3.5 || ===2.7.7` and bd >=1.3.0,<1.4 || ===1.4.0 || ===1.4.2;
      # docs/CONFIGURATION.md). Then
      # run `just fence-canary` on the new binary and widen the range deliberately. A bump inside
      # the range needs no test edit; the canary still runs on every integration land and prints
      # the versions it proved.
      beadsReleases = {
        "1.3.4" = {
          commit = "7ef2fd05eb0cd3bdbde051f93cfc14ccf270cdde";
          assets = {
            x86_64-linux = {
              asset = "beads_1.3.4_linux_amd64.tar.gz";
              hash = "sha256-F1wmkEveP/kWjSKC/2tW8XsX9gwi+lrLPazJ+zRlMDo=";
            };
            aarch64-linux = {
              asset = "beads_1.3.4_linux_arm64.tar.gz";
              hash = "sha256-9O5us+x5uy1+udcXxz77y2+nY8xw9ya00FW3Kv3WitU=";
            };
            aarch64-darwin = {
              asset = "beads_1.3.4_darwin_arm64.tar.gz";
              hash = "sha256-sIqcFb/4DEIjXzKUb5SmVmp9kJRP6K/kXz/S81BZbNs=";
            };
          };
        };
        "1.4.2" = {
          commit = "581c4b783230bee1a89d4f4818922f19881697cc";
          assets = {
            x86_64-linux = {
              asset = "beads_1.4.2_linux_amd64.tar.gz";
              hash = "sha256-FLfY7dPEWheZ9Fvf388aV92FqD7AVDLZvMj060NNZ2s=";
            };
            aarch64-linux = {
              asset = "beads_1.4.2_linux_arm64.tar.gz";
              hash = "sha256-mEu4clXLopQ0OyLMLng1Me3y4IhCoetLVWgxPdgPMxg=";
            };
            aarch64-darwin = {
              asset = "beads_1.4.2_darwin_arm64.tar.gz";
              hash = "sha256-eEVrHo2x93Azs2I3rct3ISxoiC1XFI6ufVMK8HWOdnM=";
            };
          };
        };
      };
      # Which bd each channel's toolchain ships. `default` follows `stable` (ADR OD6 a).
      beadsChannel = {
        stable = "1.3.4";
        latest = "1.4.2";
      };
      beadsReleaseFor = version: pkgs:
        let
          pin = beadsReleases.${version};
          release = pin.assets.${pkgs.stdenv.hostPlatform.system};
        in
        pkgs.stdenvNoCC.mkDerivation {
          pname = "beads";
          inherit version;
          src = pkgs.fetchurl {
            url = "https://github.com/gastownhall/beads/releases/download/v${version}/${release.asset}";
            inherit (release) hash;
          };
          sourceRoot = ".";
          # Upstream Linux bd uses the conventional glibc ELF interpreter. Relocate
          # it into the Nix closure; Darwin's archive needs no ELF relocation.
          nativeBuildInputs = pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [
            pkgs.autoPatchelfHook
          ];
          buildInputs = pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pkgs.glibc ];
          installPhase = ''
            runHook preInstall
            install -Dm755 bd "$out/bin/bd"
            install -Dm644 LICENSE "$out/share/licenses/beads/LICENSE"
            install -Dm644 README.md CHANGELOG.md -t "$out/share/doc/beads"
            runHook postInstall
          '';
          passthru.releaseCommit = pin.commit;
          meta = {
            description = "Beads issue tracker for coding agents";
            homepage = "https://github.com/gastownhall/beads";
            license = pkgs.lib.licenses.mit;
            mainProgram = "bd";
            platforms = builtins.attrNames pin.assets;
          };
        };
      # The bd of the stable toolchain: what `packages.beads` and `default` install.
      beadsRelease = beadsReleaseFor beadsChannel.stable;

      # In this hive's shared-server mode the standalone Dolt CLI IS the server, so its version
      # governs every database on the server. Dolt 2.7.7 is the pin since bh-e11pm: qualified on
      # x86_64 Linux with bd 1.3.4 from this same official v2.7.7 release (bh-2uwj1, bh-rvznw,
      # bh-6q7g3). The arm64 Linux and Darwin archives are pinned by the digest GitHub publishes
      # for each asset; nothing was run on them. Dolt 2.3.5, the pin before, is best effort
      # (docs/DOLT.md#supported-dolt-version). Installing this does not authorize opening or
      # migrating a production hive, or moving an HQ server: hq-service still requires 2.3.5.
      # The release target is 069721216544fb00c75ea2093c61b1c3ef857bd0.
      #
      # PIN BUMP => TRIGGER CANARY (ADR condition 9, bh-p07dv). The hive write guard is shaped by
      # Dolt/bd trigger behaviour measured on exactly these binaries. Moving the Dolt version here
      # (then `just toolchain-metadata`) fails `just check` if it leaves the range the canary
      # has been proved on (BH_FENCE_CANARY_DOLT_RANGE / BH_FENCE_CANARY_BD_RANGE, defaults
      # dolt `===2.3.5 || ===2.7.7` and bd >=1.3.0,<1.4 || ===1.4.0 || ===1.4.2;
      # docs/CONFIGURATION.md) or names a Dolt version no trigger profile was measured on
      # (exact versions only, bh-i9pfdm: an unrun patch release
      # inside the range fails too). Run `just fence-canary` on the new binary, add the version to
      # DOLT_PROFILES (tests/harness/trigger_canary.py) and widen the range deliberately. The
      # other measured-version tables fail closed on an unrun version too, so run their files on
      # it before adding it: MEASURED_DOLT_SEMANTICS
      # (packages/beadhive-hq-storage-dolt/tests/test_dolt_semantics_int.py) and
      # MEASURED_TLS_PLACEMENT (tests/test_dolt_tls_placement_int.py). HQ over SQL accepts only
      # src/beadhive/dolt_server_version.py's SUPPORTED_DOLT_SERVER_VERSIONS, and hq-service has
      # its own exact check. The canary still runs on every integration land, prints the
      # versions it proved, and warns when the dolt it ran on is not this pin.
      doltReleaseCommit = "069721216544fb00c75ea2093c61b1c3ef857bd0";
      doltReleaseAssets = {
        x86_64-linux = {
          asset = "dolt-linux-amd64.tar.gz";
          hash = "sha256-CH07yk+M3mEoG+5FH2AYv1L1Z0VPV4oUkznvkfRmvZI=";
        };
        aarch64-linux = {
          asset = "dolt-linux-arm64.tar.gz";
          hash = "sha256-FftFgm8+32Sq0GJ4ngUfV2n4oErCSpU29Nac1mZbGdI=";
        };
        aarch64-darwin = {
          asset = "dolt-darwin-arm64.tar.gz";
          hash = "sha256-TAU8llFxflFB/JQCdRCmW/kFP2TFtHV9OStYZEEip1w=";
        };
      };
      doltRelease = pkgs:
        let release = doltReleaseAssets.${pkgs.stdenv.hostPlatform.system}; in
        pkgs.stdenvNoCC.mkDerivation {
          pname = "dolt";
          version = "2.7.7";
          src = pkgs.fetchurl {
            url = "https://github.com/dolthub/dolt/releases/download/v2.7.7/${release.asset}";
            inherit (release) hash;
          };
          sourceRoot = builtins.replaceStrings [ ".tar.gz" ] [ "" ] release.asset;
          installPhase = ''
            runHook preInstall
            mkdir -p "$out"
            cp -R . "$out/"
            runHook postInstall
          '';
          passthru.releaseCommit = doltReleaseCommit;
          meta = {
            description = "Dolt version-controlled SQL database";
            homepage = "https://github.com/dolthub/dolt";
            license = pkgs.lib.licenses.asl20;
            mainProgram = "dolt";
            platforms = builtins.attrNames doltReleaseAssets;
          };
        };

      # Exactly what `bh` requires unconditionally, plus what it shells out to at runtime.
      # The source of truth is `src/beadhive/deps.py` — every row with `required == "always"`;
      # `setup.PROBE_TABLE` is that same derivation, not a second list (bh-hsus.3).
      #
      # DELIBERATELY HAND-MIRRORED, with a test instead of codegen (bh-hsus.2 Q4). Deriving
      # this list works two ways — `builtins.fromJSON (builtins.readFile ./deps.json)` under
      # pure eval, or import-from-derivation — but both trade a hand-mirrored flake for a
      # hand-mirrored generated file plus a codegen step, and the name -> attribute map below
      # stays manual regardless (bd is a release-pinned override, not `pkgs.bd`; git, uv and just are not
      # deps.py rows at all). `tests/test_flake_toolchain.py` is the drift gate these comments
      # were only pretending to be.
      #
      # `just` is here because the ENTRY POINT is a just recipe: install.sh (bh-q160.6) runs
      # `nix develop --command just local-install`, and without it that command dies with
      # `exec: just: not found` — measured on beadhive-factory, 2026-08-05, which is the same
      # just-circularity the mise plane hit and solved with `mise exec --`. It is not a bh
      # runtime dependency and so is deliberately not a deps.py row; it is a dependency of the
      # local-install PATH, exactly like git and uv.
      #
      # A container runtime is NOT here: it is an operator-supplied prerequisite (bh-q160.1),
      # and native mode needs none at all. Neither is an agent harness: nixpkgs carries both
      # (claude-code 2.1.220, codex 0.146.0 as of the pinned rev), but claude-code is UNFREE
      # and adding it would make every `nix develop` here fail without `allowUnfree` — which
      # is the same "you accept those terms yourself" line `harness.py` already draws.
      #
      # BY CHANNEL (bh-evydg6): the two toolchains differ in exactly one line, the bd release
      # (`beadsChannel`); everything else is shared. `stable` is what `default` builds.
      toolchainFor = channel: pkgs: [
        (beadsReleaseFor beadsChannel.${channel} pkgs)   # bd — deps.py, required always
        (doltRelease pkgs)    #      deps.py, required always
        pkgs.gh               #      deps.py, required always
        pkgs.git-workspace    #      deps.py, required always. 1.10.1 prebuilt — the mise/brew
                              #      routes both needed a Rust toolchain plus apt libssl-dev
                              #      + pkg-config.
        pkgs.procps           #      deps.py, required always (bh-x2yy0). `ps` — the orphan-seat
                              #      reap and ADR 0004's pid_start liveness probe. Undeclared
                              #      until `bh work loop` died on a host without it, as a bare
                              #      ExceptionGroup naming nothing.
        pkgs.git
        pkgs.uv               # installs bh itself
        pkgs.just             # runs `local-install`, the entry point itself (bh-q160.5)
      ];
      # THE IMAGE'S SET (bh-8b8o.1), DERIVED from the list above rather than hand-written a second
      # time. The point of nixifying docker/Dockerfile was to stop maintaining one toolchain in two
      # places; a parallel list here would reintroduce exactly that drift one layer down. Two
      # deltas, each with a reason:
      #
      #   -procps   GPL-2.0+ / LGPL-2.1+, and the same story as -git below in every respect
      #             (bh-x2yy0): the base image's apt layer already provides `ps`, and naming it
      #             here would move it into "a component we pin" where copyleft is not in
      #             ALLOWED. It IS a host requirement, hence its row in `toolchainFor` — the
      #             image satisfies that requirement from apt rather than from nix.
      #
      #   -git      GPL-2.0. It reaches the image from the base image's apt, where
      #             tests/test_component_licenses.py scopes it out as "separate programs invoked as
      #             programs", alongside Debian's hundreds of other GPL/LGPL packages. NAMING it
      #             here moves it into "a component we pin", where copyleft is not in ALLOWED and
      #             the gate correctly rejects it. What the transitive CLOSURE drags in is a
      #             different question — answered in docs/ASSURANCE.md (bh-8b8o.2): closure
      #             dependencies are base-layer, only what we NAME is a pinned component.
      #
      #   -uv       already in the image, copied by INDEX DIGEST from the official distroless uv
      #             image — a stronger pin than a nixpkgs version, and one docker/write-manifest.sh
      #             already reports. Taking it from here too would put two uv binaries on PATH with
      #             precedence decided by ordering: the same second-copy-shadows-the-first bug
      #             harness.py hit with npm-beside-native (bh-hsus.1). Caught by listing `bin/` of
      #             the built closure, which had `uv` and `uvx` in it.
      #
      #   +jq       the image's own scripts need them; docker/write-manifest.sh is jq all the way
      #   +yq-go    down. They are NOT deps.py rows and do not belong in `toolchainFor`, which
      #             states what `bh` requires on a HOST — putting them there to save three lines
      #             would make that list mean two things at once.
      #
      # `yq-go` is mikefarah's Go yq, which this repo's scripts are written against. nixpkgs' `yq`
      # is the unrelated Python jq-wrapper with different syntax; picking it would fail at runtime
      # rather than here, which is the worst place for this particular mistake to surface.
      imageToolchainFor = pkgs:
        builtins.filter (p: p != pkgs.git && p != pkgs.uv && p != pkgs.procps)
          (toolchainFor "latest" pkgs)
        ++ [ pkgs.jq pkgs.yq-go ];

      # WHAT EACH SHIPPED BINARY IS AND WHAT IT IS LICENSED UNDER (bh-8b8o.2), straight from
      # nixpkgs rather than from a comment block someone has to remember to update. Two consumers,
      # one export: docker/write-manifest.sh (which otherwise parses seven different `--version`
      # formats) and tests/test_component_licenses.py (which otherwise trusts hand-written rows).
      #
      # ALWAYS A LIST. nixpkgs' `meta.license` is a single attrset for most packages and a LIST for
      # multi-licensed ones, and a consumer written against only the first shape silently reads
      # `null` for the second. Normalising here means the gate has one shape to check and can
      # require EVERY id to be allowed, rather than whichever one happened to be first.
      #
      # MISSING BECOMES "UNKNOWN", NOT "". nixpkgs metadata is not a legal audit — it is
      # occasionally absent and occasionally wrong. An empty string reads as "no restriction" to
      # anything scanning this file; UNKNOWN is a value the gate can refuse, and does.
      spdxOf = p:
        let
          l = p.meta.license or null;
          ids =
            if l == null then [ ]
            else if builtins.isList l then map (x: x.spdxId or "UNKNOWN") l
            else [ (l.spdxId or "UNKNOWN") ];
        in
        if ids == [ ] then [ "UNKNOWN" ] else ids;

      # PACKAGE NAME != BINARY NAME for two of these, and both consumers need the binary name:
      # `bh setup check` matches manifest rows against `deps.py`, which says `bd`, and the image's
      # PATH carries `yq`. Emitting only the nixpkgs pname would rename two components in the
      # manifest and quietly break that lookup. Both names are kept — `name` is what the tool is
      # called, `package` is where it came from — so neither consumer has to guess and the source
      # field can still point at the real attribute.
      #
      # A two-entry hand map, deliberately, and it lives here beside the package list rather than
      # in a consumer: nothing derives a binary name from a derivation, and splitting the knowledge
      # from the list it describes is how the two drift.
      binOf = p:
        let n = p.pname or p.name; in
        if n == "beads" then "bd" else if n == "yq-go" then "yq" else n;

      toolchainEnv = channel: pkgs: pkgs.buildEnv {
        name = "beadhive-local-install-toolchain";
        paths = toolchainFor channel pkgs;
      };

      # THE CHANNEL BUNDLES (release-channels ADR Decisions 2 and 3; bh-6wfosk.3): one install
      # per channel, `github:beadhive/beadhive/<branch>#stable` or `#latest`, carrying the Rust
      # `bh` stamped with the channel and that channel's toolchain. `toolchain` is passed in, so
      # the toolchain each channel ships is chosen where the outputs are listed: each channel
      # takes its own toolchain (`toolchainFor <channel>`, bh-evydg6), so `stable` ships bd 1.3.4
      # and only `latest` ever ships a bd 1.4.x.
      #
      # The env NAME is the toolchain's on purpose: `setup.TOOLCHAIN_ENV_NAME` is the idempotence
      # probe of `just local-install` and `bh setup`, and a bundle carries that toolchain, so a
      # profile holding a bundle is not given a second, colliding `#default` beside it.
      # `scripts/check-channel-toolchain.py --verify-bh` builds each and checks the stamp.
      channelBundleFor = channel: toolchain: pkgs:
        let bh = bhNativeWith { releaseChannel = channel; } pkgs; in
        pkgs.buildEnv {
          name = "beadhive-local-install-toolchain";
          paths = [ bh ] ++ toolchain;
          passthru = { inherit bh; };
        };

      metadataFor = pkgs: builtins.toJSON (map (p: {
        name = binOf p;
        package = p.pname or p.name;
        version = p.version or "";
        spdx = spdxOf p;
      }) (imageToolchainFor pkgs));
    in {
      packages = forAll (system:
        let pkgs = pkgsFor system; in {
          beads = beadsRelease pkgs;
          bh = bhFor pkgs;
          # The channel bundles (bh-6wfosk.3, above). Each names its channel twice: once for the
          # stamp, once for the toolchain it ships (bh-evydg6): stable bd 1.3.4, latest bd 1.4.2.
          stable = channelBundleFor "stable" (toolchainFor "stable" pkgs) pkgs;
          latest = channelBundleFor "latest" (toolchainFor "latest" pkgs) pkgs;
          # ADR OD6 (a): `default` stays the stable toolchain without bh, so upgrading an
          # existing profile never delivers a bd 1.4.x (whose store migration is one-way).
          default = toolchainEnv "stable" pkgs;
          image = pkgs.buildEnv {
            name = "beadhive-image-toolchain";
            paths = imageToolchainFor pkgs;
          };
          # A PACKAGE rather than a plain flake attribute, so `nix build .#metadata` resolves the
          # right system on its own. The alternative — `nix eval .#metadata.<system>` — needs the
          # system string spelled out or `--impure` to read builtins.currentSystem, and the docker
          # build would have to compute it. This just builds.
          metadata = pkgs.writeText "beadhive-toolchain-metadata.json" (metadataFor pkgs);
          # The Rust `bh` in the wheel channel, with the Python payload (bh-n2g8zj).
          bh-native = bhNativeFor pkgs;
        });

      checks = forAll (system:
        let pkgs = pkgsFor system; in {
          # `packages.bh-native` runs in the wheel channel (bh-n2g8zj), in the build sandbox: no
          # network and no uv. Forced to the payload, `bh --version` answers only if the shim ran
          # its own venv's interpreter; the standalone channel would need uv (or the network) to
          # install a payload under $HOME/.beadhive/payload. Shim and payload agree on the version.
          bh-native = pkgs.runCommand "bh-native-wheel-channel" { } ''
            export HOME="$TMPDIR/home" PATH=${pkgs.coreutils}/bin
            bh=${self.packages.${system}.bh-native}/bin/bh
            test "$("$bh" --version)" = "${bhVersion}"
            test "$(BH_NATIVE=0 "$bh" --version)" = "${bhVersion}"
            test ! -e "$HOME/.beadhive/payload"
            touch "$out"
          '';
          # The channel bundles (bh-6wfosk.3), offline, with only the bundle on PATH: each `bh` is
          # the wheel channel's, stamped with its own output name, and each carries a working bd.
          channel-bundles = pkgs.runCommand "beadhive-channel-bundles" { } (pkgs.lib.concatMapStrings
            (channel: let bundle = self.packages.${system}.${channel}; in ''
              export HOME="$TMPDIR/home-${channel}" PATH=${bundle}/bin
              test "$(bh --version)" = "${bhVersion}"
              bh --version --json | ${pkgs.jq}/bin/jq -e \
                '.version == "${bhVersion}" and .release_channel == "${channel}"
                 and .release_channel_stamp == "stamped"' >/dev/null
              bd --version >/dev/null
              ${pkgs.coreutils}/bin/test ! -e "$HOME/.beadhive/payload"
            '') [ "stable" "latest" ] + ''
              ${pkgs.coreutils}/bin/touch "$out"
            '');
          # MEASUREMENT PARITY (bh-ppkfrd, see bhWith): every output that ships beadhive must
          # measure, through its own env's installed_release(), the digest
          # scripts/release-manifest.py folds from the pure wheel (the PyPI wheel, the catalogue's
          # measured digest). A divergence names the differing files and fails the build.
          release-measurement = let
            measure = pkgs.lib.fileset.toSource {
              root = ./.;
              fileset = pkgs.lib.fileset.unions [
                ./scripts/release-parity.py
                ./scripts/release-manifest.py
                ./src/beadhive/release_measurement.py
              ];
            };
            wheelDir = self.packages.${system}.bh.beadhiveWheel;
            outputs = {
              bh = self.packages.${system}.bh;
              bh-native = self.packages.${system}.bh-native;
              stable = self.packages.${system}.stable.bh;
              latest = self.packages.${system}.latest.bh;
            };
          in pkgs.runCommand "beadhive-release-measurement-parity" { } (pkgs.lib.concatStrings
            (pkgs.lib.mapAttrsToList (name: app: ''
              HOME="$TMPDIR/home-${name}" ${app.beadhiveVenv}/bin/python \
                ${measure}/scripts/release-parity.py --label packages.${name} ${wheelDir}/*.whl
            '') outputs) + ''
              ${pkgs.coreutils}/bin/touch "$out"
            '');
        } // (if system == "x86_64-linux" then {
          bh-no-nix-ld = pkgs.testers.runNixOSTest {
            name = "bh-no-nix-ld";
            # CI workers without /dev/kvm still have to boot and assert the VM.
            requiredFeatures.kvm = false;
            qemu.forceAccel = false;
            globalTimeout = 1800;
            nodes.machine = { ... }: {
              programs.nix-ld.enable = false;
              environment.systemPackages = [
                self.packages.${system}.bh
                self.packages.${system}.beads
                (doltRelease pkgs)
                pkgs.git
              ];
            };
            testScript = ''
              import time
              machine.start()
              # TCG can need more than the driver's fixed 300s shell-connect
              # window to boot. Let QEMU run before starting that window; full
              # multi-user readiness and every executable assertion remain required.
              time.sleep(240)
              machine.wait_for_unit("multi-user.target")
              machine.succeed("test \"$(bh --version)\" = \"${bhVersion}\"")
              machine.succeed("bh-host-daemon --help >/dev/null")
              machine.succeed("beadhive-frame-bridge --help >/dev/null")
              machine.succeed("bd --version")
              machine.succeed("git config --global user.name 'Beads VM Proof'")
              machine.succeed("git config --global user.email 'beads@proof.invalid'")
              machine.succeed("mkdir -p /tmp/beads-smoke")
              machine.succeed(
                "cd /tmp/beads-smoke && "
                "BEADS_SHARED_SERVER_DIR=/tmp/beads-server BEADS_DOLT_SERVER_PORT=3310 "
                "bd init --prefix proof --shared-server --skip-agents --skip-hooks --non-interactive",
                timeout=180,
              )
              machine.succeed(
                "BEADS_SHARED_SERVER_DIR=/tmp/beads-server BEADS_DOLT_SERVER_PORT=3310 "
                "bd -C /tmp/beads-smoke status --json",
                timeout=120,
              )
            '';
          };
        } else { }));

      # `nix develop` for a shell with the toolchain on PATH — how install.sh drives it.
      devShells = forAll (system:
        let pkgs = pkgsFor system; in {
          default = pkgs.mkShell { packages = toolchainFor "stable" pkgs; };
        });
    };
}

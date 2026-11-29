{pkgs}: let
  # Exactly the files the upstream watcher imports and runs, at their
  # repository-relative paths, so unrelated script changes do not rebuild it.
  watcher = pkgs.lib.fileset.toSource {
    root = ../..;
    fileset = pkgs.lib.fileset.unions [
      ../../scripts/ci/native-backport-watch.py
      ../../scripts/ci/github_api.py
      ../../scripts/ci/github_retry.py
      ../../scripts/ci/http-get.py
      ../../tests/nix/completed-resume-416.py
    ];
  };
in
  pkgs.writeShellApplication {
    name = "finite-source-update";
    runtimeInputs = with pkgs; [coreutils diffutils gh jq python3];
    text = ''
      repo_root="''${FINITE_SOURCE_ROOT:-$PWD}"
      [[ -f "''${repo_root}/flake.nix" ]] || {
        echo "Run this command from the Finite repository root" >&2
        exit 2
      }
      cd "''${repo_root}" || exit
      source_name="''${1:?usage: finite-source-update SOURCE [OUTPUT_FILE]}"
      output_file="''${2:-}"
      case "''${source_name}" in
        native-backport-watch)
          # Read-only: reports whether the upstream 416 fix is released and
          # proven. The released binary is fetched with the caller's own Nix.
          watch_arguments=(--pin "''${repo_root}/sources/determinate-nix.json")
          if [[ -n "''${output_file}" ]]; then watch_arguments+=(--github-output "''${output_file}"); fi
          if [[ -n "''${3:-}" ]]; then watch_arguments+=(--body "''${3}"); fi
          exec python3 ${watcher}/scripts/ci/native-backport-watch.py "''${watch_arguments[@]}"
          ;;
        determinate-nix)
          lock="''${repo_root}/sources/determinate-nix.json"
          [[ -f "''${lock}" ]]
          if [[ -z "''${GH_TOKEN:-''${GITHUB_TOKEN:-}}" ]]; then
            if [[ "''${GITHUB_ACTIONS:-}" == true ]]; then
              echo 'Release lookup requires GH_TOKEN or GITHUB_TOKEN in GitHub Actions' >&2
              exit 4
            fi
            GH_TOKEN="$(gh auth token)"
            export GH_TOKEN
          fi
          release="$(python3 ${../../scripts/ci/http-get.py} --github \
            https://api.github.com/repos/DeterminateSystems/nix-installer/releases/latest)"
          jq -e '.draft == false and .prerelease == false' <<<"''${release}" >/dev/null
          tag="$(jq -er '.tag_name | select(test("^v[0-9]+\\.[0-9]+\\.[0-9]+$"))' <<<"''${release}")"
          version="''${tag#v}"
          # The native runtime is deliberately coupled to the current installer
          # for as long as the pin's nativeBackport switch is not null. The
          # leftover backport files do not matter once the switch is retired.
          jq -e 'has("nativeBackport") and (.nativeBackport | type == "object" or type == "null")' "''${lock}" >/dev/null
          # FINITE_RETIRE_NATIVE_BACKPORT names the one release the watcher proved.
          # Only that exact installer version may retire the switch.
          retire_version="''${FINITE_RETIRE_NATIVE_BACKPORT:-}"
          if [[ -n "''${retire_version}" ]]; then
            jq -e '.nativeBackport != null' "''${lock}" >/dev/null || {
              echo 'The native Nix backport is already retired' >&2
              exit 6
            }
            if [[ "''${version}" != "''${retire_version}" ]]; then
              echo "The proven release ''${retire_version} is not the latest installer release (''${version}); not retiring the native Nix backport." >&2
              exit 6
            fi
          elif jq -e '.nativeBackport != null' "''${lock}" >/dev/null; then
            current_version="$(jq -er '.version | select(type == "string" and test("^[0-9]+[.][0-9]+[.][0-9]+$"))' "''${lock}")"
            if [[ "''${version}" != "''${current_version}" ]]; then
              echo "Determinate Nix ''${version} requires a coordinated native runtime update (currently ''${current_version}). See docs/native-nix-resume-backport.md." >&2
              exit 5
            fi
          fi
          asset="$(jq -ec '[.assets[] | select(.name == "nix-installer-x86_64-linux")] | select(length == 1) | .[0]' <<<"''${release}")"
          installer_url="$(jq -er --arg tag "''${tag}" '.browser_download_url | select(. == ("https://github.com/DeterminateSystems/nix-installer/releases/download/" + $tag + "/nix-installer-x86_64-linux"))' <<<"''${asset}")"
          digest="$(jq -er '.digest | select(test("^sha256:[0-9a-f]{64}$"))' <<<"''${asset}")"
          installer_sha256="''${digest#sha256:}"
          policy_url="https://raw.githubusercontent.com/DeterminateSystems/nix-installer/''${tag}/src/action/linux/selinux/determinate-nix.pp"
          file_contexts_url="https://raw.githubusercontent.com/DeterminateSystems/nix-installer/''${tag}/src/action/linux/selinux/nix.fc"
          policy_file="$(mktemp)"
          file_contexts_file="$(mktemp)"
          temporary="$(mktemp "''${lock}.XXXXXX")"
          trap 'rm -f -- "''${policy_file}" "''${file_contexts_file}" "''${temporary}"' EXIT
          python3 ${../../scripts/ci/http-get.py} --output "''${policy_file}" "''${policy_url}"
          python3 ${../../scripts/ci/http-get.py} --output "''${file_contexts_file}" "''${file_contexts_url}"
          [[ -s "''${policy_file}" && -s "''${file_contexts_file}" ]] || {
            echo 'Downloaded SELinux assets must not be empty' >&2
            exit 1
          }
          policy_sha256="$(sha256sum "''${policy_file}" | cut -d' ' -f1)"
          file_contexts_sha256="$(sha256sum "''${file_contexts_file}" | cut -d' ' -f1)"
          jq \
            --arg version "''${version}" \
            --arg installer_url "''${installer_url}" \
            --arg installer_sha256 "''${installer_sha256}" \
            --arg policy_url "''${policy_url}" \
            --arg policy_sha256 "''${policy_sha256}" \
            --arg file_contexts_url "''${file_contexts_url}" \
            --arg file_contexts_sha256 "''${file_contexts_sha256}" \
            --arg retire "''${retire_version}" '
              (if $retire != "" then .nativeBackport = null else . end) |
              .version = $version |
              .installer.url = $installer_url |
              .installer.sha256 = $installer_sha256 |
              .selinuxPolicy.url = $policy_url |
              .selinuxPolicy.sha256 = $policy_sha256 |
              .selinuxFileContexts.url = $file_contexts_url |
              .selinuxFileContexts.sha256 = $file_contexts_sha256
            ' "''${lock}" >"''${temporary}"
          changed=false
          if ! cmp --silent "''${lock}" "''${temporary}"; then
            chmod --reference="''${lock}" "''${temporary}"
            mv -- "''${temporary}" "''${lock}"
            changed=true
          fi
          ;;
        *)
          echo "Unknown source: ''${source_name}" >&2
          exit 2
          ;;
      esac
      if [[ -n "''${output_file}" ]]; then
        {
          printf 'changed=%s\n' "''${changed}"
          printf 'digest=%s\n' "''${digest}"
        } >>"''${output_file}"
      else
        jq -cn --arg source "''${source_name}" --arg digest "''${digest}" \
          --argjson changed "''${changed}" \
          '{source: $source, changed: $changed, digest: $digest}'
      fi
    '';
  }

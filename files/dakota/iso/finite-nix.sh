# shellcheck shell=sh
# Interactive login shells use the same native store as the desktop.
if [ -f /var/lib/finite-nix/control/foundation.json ] && [ /nix -ef /var/home/nix ] &&
    /etc/finite-nix/90-finite-nix --check-user &&
    [ -x /var/lib/finite-nix/bin/nix ]; then
    if [ -x /var/lib/finite-nix/runtime-bin/nix ]; then
        # A login shell can inherit only part of the manager's environment.
        for finite_bin in /var/lib/finite-nix/runtime-bin "${HOME:+$HOME/.nix-profile/bin}" \
            "${HOME:+$HOME/.local/state/nami/profile/bin}" /var/lib/finite-nix/home-tools/bin; do
            [ -n "$finite_bin" ] || continue
            case ":${PATH-}:" in
                *:"$finite_bin":*) ;;
                *) PATH="${PATH:+$PATH:}$finite_bin" ;;
            esac
        done
        unset finite_bin
        if [ -n "${HOME-}" ]; then
            for finite_share in "$HOME/.nix-profile/share" "$HOME/.local/state/nami/profile/share"; do
                case ":${XDG_DATA_DIRS-}:" in
                    *:"$finite_share":*) ;;
                    *) XDG_DATA_DIRS="$finite_share:${XDG_DATA_DIRS:-/usr/local/share:/usr/share}" ;;
                esac
            done
            unset finite_share
            export XDG_DATA_DIRS
        fi
        export NIX_CONF_DIR=/var/lib/finite-nix/control/config NIX_REMOTE=daemon
        export FINITE_RUNNING_PROFILE_PATH=/var/lib/finite-nix/home-tools/share/finite/profile.json
    fi
    case ":${PATH-}:" in
        *:/var/lib/finite-nix/bin:*) ;;
        *) PATH="${PATH:+$PATH:}/var/lib/finite-nix/bin" ;;
    esac
    export PATH
fi

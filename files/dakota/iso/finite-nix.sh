# Interactive login shells use the same native store as the desktop.
if [ -f /var/lib/finite-nix/control/foundation.json ] && [ /nix -ef /var/home/nix ] &&
    /etc/finite-nix/90-finite-nix --check-user &&
    [ -x /var/lib/finite-nix/bin/nix ]; then
    if [ -x /var/lib/finite-nix/runtime-bin/nix ]; then
        case ":${PATH-}:" in
            *:/var/lib/finite-nix/runtime-bin:*) ;;
            *) PATH="${PATH:+$PATH:}/var/lib/finite-nix/runtime-bin${HOME:+:$HOME/.nix-profile/bin}:/var/lib/finite-nix/home-tools/bin" ;;
        esac
        export NIX_CONF_DIR=/var/lib/finite-nix/control/config NIX_REMOTE=daemon
        export FINITE_RUNNING_PROFILE_PATH=/var/lib/finite-nix/home-tools/share/finite/profile.json
    fi
    case ":${PATH-}:" in
        *:/var/lib/finite-nix/bin:*) ;;
        *) PATH="${PATH:+$PATH:}/var/lib/finite-nix/bin" ;;
    esac
    export PATH
fi

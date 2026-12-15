# Append the private CLI wrappers once. Leave explicit user choices first.
case ":${PATH-}:" in
    *:/var/lib/finite-nix/bin:*) ;;
    *) if [ -x /var/lib/finite-nix/bin/nix ]; then
           export PATH="${PATH:+$PATH:}/var/lib/finite-nix/bin"
       fi ;;
esac

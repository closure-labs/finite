# Finite boot artwork

The full-size icon comes from the same PNG used at the top of the project
README. Plymouth displays its watermark at the image's pixel dimensions.
Commit the small transparent copy so that different PNG encoders on CI
runners cannot change the signed image.

To regenerate the watermark from the repository root with ImageMagick, run

```sh
magick files/system/usr/share/finite/finite-logo.png -resize 88x88 -strip PNG32:files/dakota/branding/watermark.png
```

Check both PNGs together and refresh the reviewed hashes in
`scripts/dakota/branding.py`. Recalculate the derived initramfs and native
manifest pins for both deployments. Keep the vendor archives, boot files
and their original hashes intact. Repeat full qualification before release.

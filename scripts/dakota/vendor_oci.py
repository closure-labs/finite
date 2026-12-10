"""Read stock Dakota OCI archives while preserving their signed manifest bytes."""
import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/bluebuild"))

from native_oci import DigestReader, Image as NativeImage, MANIFEST, encoded
from native_oci import sha256 as sha256


class Image(NativeImage):
    def read_descriptor(self, descriptor):
        document = super().read_descriptor(descriptor)
        if descriptor.get("mediaType") == MANIFEST and isinstance(document, dict):
            # The OCI descriptor declares the type even when the signed body omits it.
            document.setdefault("mediaType", MANIFEST)
        return document


def extract_layout(source, directory):
    directory = Path(directory)
    directory.mkdir(mode=0o700)
    image = Image(source)
    try:
        for name, member in image.members.items():
            path = directory / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            reader = DigestReader(image.archive.extractfile(member))
            with path.open("xb") as stream:
                while block := reader.read(1024**2):
                    stream.write(block)
            if name.startswith("blobs/") and reader.digest.hexdigest() != path.name:
                raise ValueError("Dakota OCI transport blob differs from its digest")
        image.index["manifests"][0].setdefault("annotations", {})["org.opencontainers.image.ref.name"] = "candidate"
        (directory / "index.json").write_bytes(encoded(image.index))
    finally:
        image.close()
    return f"oci:{directory}:candidate"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("layout", type=Path)
    arguments = parser.parse_args()
    print(extract_layout(arguments.archive, arguments.layout))

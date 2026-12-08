"""Generate Python stubs from the sibling LMB checkout's public protobufs."""

import argparse
from pathlib import Path


_ROOT = Path(__file__).resolve().parents[1]
_FILES = (
    "lmb/orderentry/v1/order_entry.proto",
    "lmb/marketdata/v1/market_data.proto",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lmb", type=Path, default=_ROOT.parent / "LMB", help="LMB checkout")
    args = parser.parse_args()
    sources = args.lmb.resolve() / "api-proto" / "src" / "main" / "proto"
    for filename in _FILES:
        if not (sources / filename).is_file():
            parser.error(f"LMB protobuf file not found: {sources / filename}")

    try:
        from google.api import annotations_pb2
        from grpc_tools import protoc
    except ImportError as exc:
        parser.error(f"Install the project with its codegen extra first ({exc})")

    google_include = Path(annotations_pb2.__file__).resolve().parents[2]
    grpc_include = Path(protoc.__file__).resolve().parent / "_proto"
    output = _ROOT / "src"
    output.mkdir(exist_ok=True)
    result = protoc.main(
        [
            "grpc_tools.protoc",
            f"-I{sources}",
            f"-I{google_include}",
            f"-I{grpc_include}",
            f"--python_out={output}",
            f"--grpc_python_out={output}",
            *(str(sources / filename) for filename in _FILES),
        ]
    )
    if result:
        raise SystemExit(result)


if __name__ == "__main__":
    main()

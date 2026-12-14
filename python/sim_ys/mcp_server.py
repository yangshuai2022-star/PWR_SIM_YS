"""Start the bundled stdio service without claiming the official SDK namespace."""

from pathlib import Path
import sys


def main():
    checkout = Path(__file__).resolve().parents[2]
    if (checkout / "mcp/sim_ys_mcp/server.py").is_file():
        sys.path[:0] = [str(checkout / "mcp"), str(checkout)]
    from sim_ys_mcp.server import main as serve

    return serve()


if __name__ == "__main__":
    main()

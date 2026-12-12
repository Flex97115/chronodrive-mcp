"""chronodrive-mcp            run the MCP server on stdio
chronodrive-mcp check      contract check against the live site (exit 1 on any failure)
    --roundtrip QUERY      also add then remove one product found with QUERY (TEST account with an empty cart only)
    --report FILE          write a Markdown report
    --github-issue O/R     open / comment / close the "site-change" issue of that repo (token in GITHUB_TOKEN);
                           a blocked network (403) never opens an issue
"""
import argparse
import sys
from pathlib import Path

from chronodrive_mcp import config


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="chronodrive-mcp", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")
    check = sub.add_parser("check")
    check.add_argument("--roundtrip", metavar="QUERY")
    check.add_argument("--report", type=Path)
    check.add_argument("--github-issue", metavar="OWNER/REPO")
    args = parser.parse_args(argv)

    if args.command == "check":
        from chronodrive_mcp.check import report, run_check
        steps = run_check(config.make_client(), args.roundtrip)
        text = report(steps)
        print(text)
        if args.report:
            args.report.write_text(text)
        if args.github_issue:
            import os

            from chronodrive_mcp.issues import sync_issue
            print(sync_issue(args.github_issue, os.environ["GITHUB_TOKEN"], steps))
        return 0 if all(s.ok for s in steps) else 1

    from chronodrive_mcp.server import build_server
    from chronodrive_mcp.service import Service
    service = Service(client_factory=config.make_client, db_path=config.state_dir() / "history.db")
    build_server(service).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())

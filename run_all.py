"""Update a Chinese GB library using immutable catalog snapshots."""
import argparse
from pathlib import Path
import library


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=library.d.OUTPUT)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--retry-unavailable', action='store_true')
    parser.add_argument('--insecure-official-tls', action='store_true')
    parser.add_argument('--import-baseline', action='store_true', help='接入已有库，使用已验证的2026-11-27中文快照')
    args = parser.parse_args()
    try:
        return library.run_job(args.output, args.resume, args.insecure_official_tls,
                               args.retry_unavailable, args.import_baseline)
    except (ValueError, RuntimeError) as exc:
        print(str(exc), flush=True)
        return 1

if __name__ == '__main__':
    raise SystemExit(main())

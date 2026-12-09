"""Prepare a SQLite library and the selected local search model pair."""
import argparse
from pathlib import Path

try:
    from .common import DEFAULT_INDEX_PATH, DEFAULT_KB_DIR
    from .library_pipeline.profile_workflow import prepare_profile
    from .qwen_search.profiles import load_profile, safe_error
except ImportError:
    from common import DEFAULT_INDEX_PATH, DEFAULT_KB_DIR
    from library_pipeline.profile_workflow import prepare_profile
    from qwen_search.profiles import load_profile, safe_error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['all'])
    parser.add_argument('--kb-dir', type=Path, default=DEFAULT_KB_DIR)
    parser.add_argument('--index', type=Path, default=DEFAULT_INDEX_PATH, help='Optional existing SQLite seed.')
    parser.add_argument('--profile', type=Path)
    parser.add_argument('--batch-size', type=int, choices=range(1, 9), default=8)
    parser.add_argument('--device', choices=['auto', 'cpu', 'cuda'], default='auto')
    parser.add_argument('--reuse-vectors', type=Path, action='append', default=[])
    args = parser.parse_args(argv)
    try:
        profile = load_profile(args.profile)
        if profile is None:
            parser.error('Choose a local search profile with --profile or THEOLOGIA_SEARCH_PROFILE.')
        prepare_profile(args.kb_dir, args.index, profile, device=args.device,
                        batch_size=args.batch_size, reuse_vectors=args.reuse_vectors)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, ImportError) as error:
        parser.error(safe_error(error))


if __name__ == '__main__':
    main()

"""Native operator CLI: read as the bot; no listeners, polling, grants or writes."""
import argparse
import asyncio
import json
import sys
from .client import Client, APIError
from .history import read_history


def setup_parser(parser):
    parser.add_argument('--chat', required=True, help='Explicit chat:<id>; not user:<id>')
    parser.add_argument('--count', type=int, default=50, help='One page, 1..100 messages')
    parser.add_argument('--before-ms', type=int, default=None, help='Upper timestamp boundary, milliseconds')
    parser.add_argument('--after-ms', type=int, default=None, help='Lower timestamp boundary, milliseconds')


async def run(args):
    from gateway.config import load_gateway_config
    from hermes_constants import get_hermes_home
    from .initmax import owner_scope
    from .config import Settings
    with owner_scope(get_hermes_home()):
        config = load_gateway_config()
        pconfig = next((p for k, p in config.platforms.items() if getattr(k, 'value', k) == 'max'), None)
        if pconfig is None:
            raise ValueError('MAX configuration unavailable')
        settings = Settings.from_platform(pconfig)
        client = Client(settings.token, ca_file=pconfig.extra.get('ca_file'), timeout=20, retries=1)
        try:
            return await read_history(client, args.chat, count=args.count,
                                      before_ms=args.before_ms, after_ms=args.after_ms)
        finally:
            await client.close()


def dispatch(args):
    try:
        data = asyncio.run(run(args))
    except APIError as error:
        print(json.dumps({'error': 'max_read_failed', 'status': error.status, 'code': error.code}), file=sys.stderr)
        return 1
    except (ValueError, TypeError, OSError):
        print(json.dumps({'error': 'max_read_invalid_input_or_configuration'}), file=sys.stderr)
        return 2
    print(json.dumps(data, ensure_ascii=False))
    return 0


def main():
    parser = argparse.ArgumentParser(description='Read one history page as the MAX bot (operator only).')
    setup_parser(parser)
    return dispatch(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())

"""Reviewable batch operations over the same workbench API."""
from .cli_workbench import NOT_HANDLED


class BatchResult(dict):
    def __init__(self, value, exit_code=0):
        super().__init__(value)
        self.exit_code = exit_code


def extend_parser(group, leaf):
    from . import cli_batch_runs, cli_batch_history
    commands = group('batch', 'Plan preset-based experiments or locate and manage fixed history selections')
    cli_batch_runs.register(commands, leaf)
    cli_batch_history.register(commands, leaf)


def dispatch_batch(args, client):
    if args.group != 'batch':
        return NOT_HANDLED
    from . import cli_batch_runs, cli_batch_history
    result = cli_batch_runs.dispatch(args, client)
    return cli_batch_history.dispatch(args, client) if result is NOT_HANDLED else result

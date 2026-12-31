"""Console command completion and argument handling without terminal or RPC I/O."""
import decimal
import json
import re
import shlex
from os.path import commonprefix


# Available before the first update or if the node restricts the help RPC.
DEFAULT_COMMANDS = (
    'getbalance', 'getblock', 'getblockchaininfo', 'getblockcount', 'getblockhash',
    'getblockheader', 'getchaintips', 'getconnectioncount', 'getmininginfo',
    'getnetworkinfo', 'getnewaddress', 'getpeerinfo', 'getrawmempool',
    'getrawtransaction', 'gettransaction', 'getwalletinfo', 'help', 'listunspent',
    'sendall', 'walletlock', 'walletpassphrase', 'walletpassphrasechange',
)


def command_names(help_text):
    """Get method names from the node's grouped help output, ignoring headings."""
    if not isinstance(help_text, str):
        return []
    names = set()
    for line in help_text.replace('\\n', '\n').splitlines():
        fields = line.split()
        if fields and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', fields[0]):
            names.add(fields[0])
    return sorted(names)


def complete_command(text, cursor, step, names):
    """Successive Tabs use the original prefix, retaining any arguments."""
    match = re.match(r'\s*(?:help\s+)?(\S*)', text)
    start, end = match.span(1)
    if not start <= cursor <= end:
        return text, cursor
    prefix = text[start:cursor].lower()
    choices = [name for name in names if name.lower().startswith(prefix)]
    if not choices:
        return text, cursor
    if len(choices) > 1:
        common = commonprefix(choices)
        if len(common) > len(prefix):
            if step == 0:
                return text[:start] + common + text[end:], start + len(common)
            step -= 1
    replacement = choices[step % len(choices)]
    if end == len(text):
        replacement += ' '
    return text[:start] + replacement + text[end:], start + len(replacement)


# Zero-based positional arguments. Use a reusable prompt in history even
# when a known secret was originally entered directly on the command line.
_PRIVATE_ARGS = {
    'walletpassphrase': {0: 'passphrase'},
    'walletpassphrasechange': {0: 'oldpassphrase', 1: 'newpassphrase'},
    'encryptwallet': {0: 'passphrase'},
    'createwallet': {3: 'passphrase'},
    'migratewallet': {1: 'passphrase'},
    'importprivkey': {0: 'privkey'},
    'sethdseed': {1: 'seed'},
    'signmessagewithprivkey': {0: 'privkey'},
    'signrawtransactionwithkey': {1: 'privkeys'},
    'signrawtransaction': {2: 'privkeys'},
    'importmulti': {0: 'requests'},
    'importdescriptors': {0: 'descriptors'},
    'getdescriptorinfo': {0: 'descriptor'},
    'deriveaddresses': {0: 'descriptor'},
}
_MAX_ARGS = {
    'encryptwallet': 1, 'walletpassphrasechange': 2, 'walletpassphrase': 3,
    'migratewallet': 2, 'sethdseed': 2,
}
_PROMPT = re.compile(r'\(\$([A-Za-z_][A-Za-z0-9_]*)\)')
_FIELD = re.compile(r'''\s*("(?:[^"\\]|\\.)*"|'[^']*'|[^\s'"]\S*)(?=\s|$)''')
# Check required types and keep objects next to arrays in the same argument
# positions, even when an object contains spaces.
_JSON_ARGS = {
    ('listunspent', 2): list, ('listunspent', 4): dict,
    ('sendall', 0): list, ('sendall', 4): dict,
    ('sendmany', 1): dict, ('sendmany', 4): list,
    ('createrawtransaction', 0): list, ('createrawtransaction', 1): (list, dict),
    ('signrawtransactionwithkey', 1): list, ('signrawtransaction', 2): list,
    ('importmulti', 0): list, ('importmulti', 1): dict, ('importdescriptors', 0): list,
}
# Labels, comments and messages can themselves look like arrays.
_TEXT_ARGS = {
    'getnewaddress': (0,), 'getaddressesbylabel': (0,), 'setlabel': (1,),
    'importaddress': (1,), 'importpubkey': (1,), 'importprivkey': (1,),
    'addmultisigaddress': (2,), 'sendtoaddress': (2, 3), 'sendmany': (0, 3),
    'signmessage': (1,), 'signmessagewithprivkey': (1,), 'verifymessage': (2,),
}
_JSON = json.JSONDecoder(parse_float=decimal.Decimal)
_JSON_STRING = re.compile(r'''(?:"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')''')


def _json_string(match):
    """Convert single-quoted strings without touching apostrophes in JSON strings."""
    token = match.group()
    if token.startswith('"'):
        return token
    return '"' + token[1:-1].replace("\\'", "'").replace('"', '\\"') + '"'


def _read_container(method, index, text, start=0):
    """Read one JSON argument, including arrays for unknown fork-specific RPCs."""
    expected = _JSON_ARGS.get((method, index))
    if expected is None:
        if (not text.startswith('[', start) or index in _TEXT_ARGS.get(method, ())
                or index in _PRIVATE_ARGS.get(method, {})):
            return None, start
    try:
        parsed, end = _JSON.raw_decode(text, start)
    except json.JSONDecodeError:
        # A leading bracket alone (e.g. [::1]:8333) need not mean an array.
        if expected:
            raise
        return None, start
    if expected and not isinstance(parsed, expected):
        raise ValueError('Unexpected JSON type for RPC argument')
    return parsed, end


def _fields(line):
    """Keep the original quoting and leave unquoted paths and JSON intact."""
    line = line.strip()
    fields = []
    pos = 0
    while pos < len(line):
        match = _FIELD.match(line, pos)
        if not match:
            raise ValueError('Unmatched quotes')
        token = match.group(1)
        pos = match.end()
        if fields and token[0] in '[{':
            # An unquoted array or object may span several whitespace-separated words.
            start = match.start(1)
            parsed, end = _read_container(fields[0].lower(), len(fields) - 1, line, start)
            if parsed is not None:
                if end < len(line) and not line[end].isspace():
                    raise ValueError('Expected a space after the JSON argument')
                token = line[start:end]
                pos = end
        fields.append(token)
    if not fields or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]*', fields[0]):
        raise ValueError('Invalid RPC command name')
    return fields[0], fields[1:]


def _unquote(token):
    return shlex.split(token)[0] if token[0] in ('"', "'") else token


def prepare_request(line, ask=None):
    """Keep secret values separate from the only command text allowed in history."""
    method, args = _fields(line)
    name = method.lower()
    known = _PRIVATE_ARGS.get(name, {})
    # Reject ambiguous unquoted passphrases instead of saving stray words.
    if name in _MAX_ARGS and len(args) > _MAX_ARGS[name]:
        raise ValueError('Quote passphrases containing spaces')
    if name == 'walletpassphrase' and len(args) > 1:
        timeout = _unquote(args[1])
        if not (timeout.isdigit() or _PROMPT.fullmatch(timeout)):
            raise ValueError('Quote passphrases containing spaces')
        # Some forks also accept a boolean staking-only flag.
        if len(args) == 3 and args[2].lower() not in ('true', 'false', '0', '1'):
            raise ValueError('Quote passphrases containing spaces')
    secrets = {}
    prompted = {}
    for index, token in enumerate(args):
        value = _unquote(token)
        match = _PROMPT.fullmatch(value)
        if match:
            label = match.group(1)
            if ask is None:
                raise ValueError('Missing private input')
            if label not in prompted:
                prompted[label] = ask(label)
                if not prompted[label]:
                    return None
            secrets[index] = prompted[label]
        elif index in known:
            secrets[index] = value
            args[index] = '"($%s)"' % known[index]

    if not secrets:
        return {'consolecommand': line}
    # Rebuild from tokens so neither quoting nor whitespace can reintroduce
    # the original secret into the command shown when the user presses Up.
    return {'consolecommand': ' '.join([method] + args), 'console_secrets': secrets}


def rpc_arguments(command, secrets):
    """Only decode private input when the RPC explicitly takes an array."""
    method, args = _fields(command)
    name = method.lower()
    for index, value in enumerate(args):
        if index in secrets and _JSON_ARGS.get((name, index)) is not list:
            args[index] = secrets[index]
            continue
        if value == 'null' and ((name == 'sendall' and index > 0) or name == 'listunspent'):
            args[index] = None
            continue
        text = secrets[index] if index in secrets else _unquote(value)
        source = text.strip()
        if source.startswith(('[', '{')) and "'" in source:
            source = _JSON_STRING.sub(_json_string, source)
        parsed, end = _read_container(name, index, source)
        if parsed is not None:
            if end != len(source):
                raise ValueError('Unexpected text after the JSON argument')
            args[index] = parsed
        elif value[0] in ('"', "'"):
            args[index] = text
        elif value.isdigit():
            args[index] = int(value)
        elif value.lower() in ('true', 'false'):
            args[index] = value.lower() == 'true'
        else:
            try:
                args[index] = decimal.Decimal(value)
            except decimal.InvalidOperation:
                pass
    return method, args

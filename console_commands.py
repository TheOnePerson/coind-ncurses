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
# Only decode containers where the RPC expects them. Labels and passphrases
# can themselves look like JSON and must remain literal strings.
_JSON_ARGS = {('sendall', 0): list, ('sendall', 4): dict}
_JSON = json.JSONDecoder(parse_float=decimal.Decimal)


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
        if fields and (fields[0], len(fields) - 1) in _JSON_ARGS and token[0] in '[{':
            # An unquoted array or object may span several whitespace-separated words.
            start = match.start(1)
            _, pos = _JSON.raw_decode(line, start)
            if pos < len(line) and not line[pos].isspace():
                raise ValueError('Expected a space after the JSON argument')
            token = line[start:pos]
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
    """Prompt values are literal strings. Never reparse or infer their type."""
    method, args = _fields(command)
    for index, value in enumerate(args):
        if index in secrets:
            args[index] = secrets[index]
        elif method == 'sendall' and index > 0 and value == 'null':
            args[index] = None
        elif (method, index) in _JSON_ARGS:
            # Accept both native JSON and bitcoin-cli's single-quoted form.
            parsed = _JSON.decode(_unquote(value))
            if not isinstance(parsed, _JSON_ARGS[method, index]):
                raise ValueError('Unexpected JSON type for RPC argument')
            args[index] = parsed
        elif value[0] in ('"', "'"):
            args[index] = _unquote(value)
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

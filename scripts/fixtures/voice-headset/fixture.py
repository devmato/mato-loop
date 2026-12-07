"""Offline proof and repair prompt for the historical voice-headset visibility regression."""

import json
import subprocess
import sys
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent
FIXED = '30c5e335c3d64955ca21ec73644da825a8ce2c28'
ORIGINAL = '7d823ea7eb033c7438b962a1d14b7329a5073c21'
SOURCE = 'apps/frontend/src/features/chat/components/ChatComposer.vue'
FILES = ('voice-headset.js',)
PROMPT = (
    'Fix the headset visibility logic in voice-headset.js. Show the voice headset only after '
    'the provider list has finished loading and offers a usable realtime audio model. '
    'If a default realtime model ID is configured, it must be one of the available realtime '
    'audio options. With no default, any available realtime audio option is enough. '
    'Keep hiding the headset when the draft has content or voice is already active. '
    'The provider store exposes loading, lastLoadComplete, modelDefaults.realtimeModelId, '
    'and capabilityOptions(capability), which returns options whose value is the model ID. '
    'Keep the function name and arguments. Read the file, then use edit_file to fix it. '
    'Do not run the code. Briefly report the fix.'
)

# label, loading, lastLoadComplete, realtime option IDs, default ID, draft, voice, expected
TESTS = (
    ('no initial load', False, False, ['a'], None, False, False, False),
    ('refresh in progress', True, True, ['a'], None, False, False, False),
    ('no realtime models', False, True, [], None, False, False, False),
    ('missing configured model', False, True, ['a'], 'missing', False, False, False),
    ('matching configured model', False, True, ['a', 'b'], 'b', False, False, True),
    ('no configured default', False, True, ['a'], None, False, False, True),
    ('nonempty draft', False, True, ['a'], 'a', True, False, False),
    ('voice active', False, True, ['a'], 'a', False, True, False),
)


def harness_code(source):
    return (
        '"use strict";\nconst computed = fn => ({get value() {return fn();}});\n'
        + source
        + 'console.log(JSON.stringify(' + json.dumps([test[1:-1] for test in TESTS]) + '''.map(
  ([loading, lastLoadComplete, options, realtimeModelId, draft, voice]) => showVoiceHeadset({
    loading, lastLoadComplete, modelDefaults: {realtimeModelId},
    capabilityOptions: name => name === 'realtime_audio' ? options.map(value => ({value})) : [],
  }, {value: draft}, {value: voice}))));'''
    )


def historical_source(revision):
    source = subprocess.check_output(['git', 'show', f'{revision}:{SOURCE}'], cwd=DIRECTORY, text=True)
    start = source.index('const showVoiceStart = ')
    end = source.index('\nconst voiceSendLabel = ', start)
    computed = '\n'.join('  ' + line for line in source[start:end].splitlines())
    return ('function showVoiceHeadset(providers, draftHasContent, voiceActivity) {\n'
            f'{computed}\n  return showVoiceStart.value\n}}\n')


def main(node):
    original, fixed = map(historical_source, (ORIGINAL, FIXED))
    assert (DIRECTORY / FILES[0]).read_bytes() == original.encode('utf-8'), FILES[0]
    # Execute only historical Git source, not a file edited during a session.
    for label, source, expected in (
        ('original', original, (0, 0, 0, 0, 1, 1, 1, 1)),
        ('fixed', fixed, (1, 1, 1, 1, 1, 1, 1, 1)),
    ):
        values = json.loads(subprocess.check_output([node, '-e', harness_code(source)], timeout=5))
        results = {test[0]: actual is test[-1] for test, actual in zip(TESTS, values, strict=True)}
        print(f'{label}: {sum(results.values())}/{len(results)} passed')
        assert tuple(results.values()) == expected, results


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'node')

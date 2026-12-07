# Voice-headset repair fixture

For a manual repair exercise, upload **only** `voice-headset.js` in a fresh session and use `PROMPT` from `fixture.py`. The `TESTS` cases describe what the repair must preserve. The offline proof below does not grade session output.

This reduced UI logic fixture tests the visibility decision, not Vue reactivity, DOM rendering, or voice connections. The proof reconstructs the original and fixed logic from `ChatComposer.vue` at `7d823ea7eb033c7438b962a1d14b7329a5073c21` and `30c5e335c3d64955ca21ec73644da825a8ce2c28`, respectively, and verifies that the supplied original matches byte for byte.

```bash
python3 scripts/fixtures/voice-headset/fixture.py
```

Expected: original **4/8**, fixed **8/8**. Pass a Node executable path as the first argument if `node` is not on `PATH`. This command runs only trusted Git-derived source, never model artifacts. It does not start the application or contact a provider.

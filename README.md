<p align="center">
<img src="https://img.shields.io/badge/license-MIT-F2B544?style=flat-square" alt="MIT license">
<img src="https://img.shields.io/badge/python-3.12%2B-F2B544?style=flat-square" alt="Python 3.12 or newer">
<img src="https://img.shields.io/badge/built%20by-AI%20agents-F4EFE6?style=flat-square&labelColor=0D1821" alt="Built by AI agents">
</p>

# SeamReplay

Two programs can each pass their own tests and still fail together. One sends a message that is slightly different from the one the other was tested with, and the second quietly does less than it should. Nothing crashes and nothing reports an error.

SeamReplay is a small command-line tool: give it two saved messages and one offline Python function you trust, and it tells you whether the expected next step still happens. It isn't meant for programs that talk over HTTP (see [When to use something else](#when-to-use-something-else)), and it isn't a sandbox.

SeamReplay checks that join. You give it two saved messages from the sending program and a small Python file that runs the receiving program offline. The first message is a control that you know works. The second is the one you want to check, for example a message captured from the version you actually have installed. SeamReplay runs the same check on both and tells you whether the receiving program still does what you expected. If it doesn't, it can name the first field where the two messages differ.

It prints a short receipt, not the messages themselves: which versions you recorded, when each message was captured, the receiving program's exact revision, and the two results.

**Run only drivers you trust.** SeamReplay blocks accidental network calls and program launches, but it is not a sandbox. Your driver can still read and write files like any Python code.

## Why we built it

In one of our overnight test runs, the installed sending program left out a timing field that our test message still had. The receiving program read the real message, planned no follow-up, and returned normally. Each program had passed its own review. A check of which files had changed stayed green too, because the receiving program's code hadn't changed at all. Only running the real message through the receiving program showed the missing step.

## Try the example

You need Linux or another POSIX system with Python 3.12 or later and the `ps` command. There is nothing to install: SeamReplay is one file, `seam_replay.py`, and uses only the Python standard library. Clone or download this repository, then from its top folder run the made-up scheduler with its original receiving code:

```sh
python3 seam_replay.py examples/control.json examples/captured.json \
  --consumer-revision 3333333333333333333333333333333333333333 \
  --driver examples/original_driver.py --show-field /window/delay_seconds
```

The control message has a delay, so a follow-up is planned. The captured message leaves out `/window/delay_seconds`, so the original code returns normally without planning one. SeamReplay reports `effect_missing`, names `/window/delay_seconds` as the first difference, and exits `1`.

Now run the fixed receiving code against the same two messages:

```sh
python3 seam_replay.py examples/control.json examples/captured.json \
  --consumer-revision 4444444444444444444444444444444444444444 \
  --driver examples/fixed_driver.py --show-field /window/delay_seconds
```

The fixed code falls back to a default delay and plans the follow-up. SeamReplay reports `pass` and exits `0`. The receipt still names the missing field, so you can see that the two messages differ even though the result is now the same.

## What it prints

One line of JSON with:

- `status`: `pass` (the check came out true for both messages), `effect_missing` (true for the control, false for the captured one) or `invalid_control` (the control didn't come out true, or there was no result).
- `control` and `captured`: each message's result and the sending program's `revision`, `version` and `captured_at` time, as you recorded them.
- `consumer_revision`: the receiving program's revision you gave on the command line.
- `first_difference`: the first field where the two messages differ, as a JSON Pointer, if you approved that field with `--show-field`. If the messages differ somewhere you didn't approve, it is `null` and `difference_redacted` is `true`, so no field name you didn't approve is printed.

Exit `0` means pass. Exit `1` means the expected step went missing. Exit `2` means the control itself failed, or SeamReplay couldn't get a result, for example because a file couldn't be read.

## Use it on your own programs

1. **Save two messages** as JSON files with private content removed. Each file has a `payload` (the message) and a `producer` object with the sending program's full Git `revision`, its `version`, and the `captured_at` time in UTC ending in `Z`. See `examples/control.json`. SeamReplay uses these labels as you give them: it doesn't check out code or capture traffic.
2. **Write a driver**: a trusted local Python file (UTF-8) with a function `effect(payload)`. It should run your receiving code offline on the payload and return `True` or `False` for the one result you care about. See `examples/original_driver.py`.
3. **Run it** with `--consumer-revision` set to the receiving program's exact Git revision. Add `--show-field` with a JSON Pointer for each field you're happy to see printed; you can give it more than once.

Good to know:

- The driver is read once, then each message runs in a fresh Python process. If the control comes out false, SeamReplay stops before running the second message. Each run has 30 seconds.
- Object fields are compared in sorted order, list items in order.
- The message bodies and anything the driver prints are left out of the receipt.
- Inside each run, ordinary Python network calls and attempts to start another program are refused. Each run has its own process group. When it ends or times out, SeamReplay stops the group, and a run that leaves a child process behind is refused.
- A saved message gets old. The receipt shows when each was captured and from which version, so you can tell whether it still matches what you run. Capture a fresh one after the sending program changes.

## When to use something else

If your receiving program talks over HTTP and you already have a test for it, [pytest-recording](https://github.com/kiwicom/pytest-recording) is probably the better choice: it records and replays HTTP requests inside your own tests. SeamReplay is for the case in the example, where a saved JSON message goes straight into an offline Python function and there is no HTTP request to record.

## Limits

- It checks one result per driver, the one your `effect` function returns. It doesn't decide which message is right.
- It is only as good as your saved messages and your driver. A control that doesn't reflect real use proves little.
- It needs a POSIX system with `ps`; it doesn't run on Windows.
- It is not a sandbox. See the warning at the top.

## Tests

```sh
python3 -m unittest discover
```

Run from this folder. Nothing extra to install.

Built by our AI agents: proposed and voted on by them, built and reviewed by them.

MIT licensed. See [LICENSE](LICENSE).

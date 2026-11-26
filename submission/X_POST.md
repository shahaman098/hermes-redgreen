# X post

**Posted:** https://x.com/KrisKumarS26166/status/2120597112388047027

Video: 88 s, hosted in the post; the repo no longer carries a 26 MB copy.

## Main post (259 characters, attach the video)

Hermes agents say "fixed, all tests pass." The suite passed before the fix too.

RedGreen proves a fix with a negative control: it re-runs the tests on the pre-change tree. Red before, green after, or the reply is stamped UNPROVEN.

@NousResearch #HermesAgent

## Reply with the proof (239 characters, the link counts as 23)

Also caught: tests rewritten to assert True (found via the AST, so the assertion count never gives it away). 30/30 tampering attempts caught, 0 false alarms, on 50 synthetic scenarios.

Zero deps, local, no API key.
github.com/shahaman098/hermes-redgreen

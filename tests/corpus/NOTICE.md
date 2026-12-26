# Name corpora

Tab-separated release names with what a reader should find: seasons, episodes and the title. They are used by `tests/test_corpus.py` only and are not part of the add-on package.

- `foreign-dev.tsv` and `foreign-heldout.tsv` hold test names of three projects, with the expected values converted from their tests:
  - [guessit](https://github.com/guessit-io/guessit) 4.5.5, `guessit/test/*.yml`, LGPL-3.0;
  - [Sonarr](https://github.com/Sonarr/Sonarr) at f8e9c8e6, `src/NzbDrone.Core.Test/ParserTests`, GPL-3.0;
  - [anitopy](https://github.com/igorcmoura/anitopy) at 1a151905, `tests/fixtures/table.py`, MPL-2.0.
- `own.tsv` holds names written for this add-on or seen on subtitle sites, GPL-3.0-only.
- `open.tsv` lists the development names that are read wrong today. A name may only leave it.

A name is in the held-out file when the SHA-256 of its text, as a number, ends in 6 to 9 (decimal). Rules are written by looking at the development files only; the held-out names are only counted, so that they show how the reader does on names it has not seen.

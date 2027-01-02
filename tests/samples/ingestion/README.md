# Ingestion samples

Excerpts of public-domain texts (US) from Project Gutenberg. Each one shows writing habits from
[script lines](../../../docs/design/script-lines.md) and [expressive script](../../../docs/design/expressive-script.md).
The text is unchanged apart from carriage returns being stripped. Each excerpt starts and ends on a paragraph boundary,
and `* * *` separates excerpts taken from different places in the same book.

| File | Source | Shows |
|---|---|---|
| `earnest-name-on-its-own-line.txt` | Oscar Wilde, *The Importance of Being Earnest* (1895), Gutenberg #844 | Script lines, block form: `ALGERNON.` alone on a line with the speech on the next, no indent; `[stage directions]` on their own lines and leading a speech |
| `pygmalion-caps-label-and-direction.txt` | G. B. Shaw, *Pygmalion* (1913), #3825 | Script lines with an inline label in capitals and no colon: `THE NOTE TAKER [promptly] Hoxton.`; multi-word labels; a label that changes for one speaker (THE SARCASTIC BYSTANDER / THE SARCASTIC ONE); the drawn-out `Y-e-e-e-es` |
| `ulysses-prose-into-script.txt` | James Joyce, *Ulysses* (1922), #4300 | A story switching from prose into script: the end of episode 14, then the start of "Circe". Colon labels (`THE CALLS:`), `_(italic directions)_` both standing alone and inside a speech, and a label alone on its line with indented verse under it |
| `railway-children-caps-emphasis.txt` | E. Nesbit, *The Railway Children* (1906), #1874 | Stress in capitals inside dialogue: `CAN girls help`, `HAD got`, `NOW`, `WON'T`; a syllable stammer, `un-un-ungentlemanly`; tags with manner (`asked doubtfully`, `sobbed Phyllis`) |
| `secret-garden-stutters.txt` | F. H. Burnett, *The Secret Garden* (1911), #113 | Stutters in a sobbing scene: `Sh-show`, `She-she'll`, `C-could`; tags with manner (`choked out`, `said pathetically`) |
| `jeeves-hyphen-asides-and-stammers.txt` | P. G. Wodehouse, *My Man Jeeves* (1919), #8164 | Rushed hyphen-chains: `my-lord-the-carriage-waits look`, `this-is-the-life written all over her`; a stammer with its tag, `"Y-yes," he stammered; "I—I thought"`; a chorus, `They all shouted "What!" exactly at the same time` |
| `holmes-untagged-exchanges.txt` | A. Conan Doyle, *The Adventures of Sherlock Holmes* (1892), #1661 | Long two-party exchanges with no tags. Holmes and the King of Bohemia trade 27 bare lines, with Watson (the narrator) also in the room. Holmes and Miss Sutherland trade 17 after a tagged lead-in. A name inside a line marks who is being spoken to ("Doctor", "Mr. Holmes"), not who is speaking |
| `jane-eyre-first-person.txt` | Charlotte Brontë, *Jane Eyre* (1847), #1260, chapter XIV | A first-person narrator who speaks: Jane and Mr. Rochester trade some 60 lines, most untagged, and both say "I" throughout, so "I" inside a quote doesn't mark the narrator. Jane's quoted thoughts (`"And so may you," I thought`), a she/he pair for pronouns, and Adèle's French |
| `alice-italics-tags-and-chorus.txt` | Lewis Carroll, *Alice's Adventures in Wonderland* (1865), #11 | `_italics_` for stress, many speech tags with manner (`sighed the Lory`), and a chorus: `the others all joined in chorus, "Yes, please do!"` |

## Not covered yet

The public-domain texts searched had none of these. They need the story you're cleaning, or short made-up samples:

- the colon and dash forms in modern prose (`Beth: Hello there!`, `Beth -- Hello there!`), and chat logs;
- a stutter spaced out or broken with ellipses (`W W Where`, `Wh... wha... wh... where?`);
- emphasis in full capitals on a whole word in modern style (`BELIEVE`), and `*asterisk*` emphasis.

# SoulX-Singer phone set snapshot

`bdf_studio/resources/soulx_phone_set.json` is an unmodified copy of
`soulxsinger/utils/phoneme/phone_set.json` from Soul-AILab/SoulX-Singer at
commit `81aeb3ae772c70093c3de74dc23c92d983801ae4`. The vendored JSON is
44,629 bytes, contains 2,820 tokens, and has SHA-256
`1f28c4fdf8e9b68af42ef706b92b7fa86eb857555610ba271d84148776d5c3b8`.

Upstream project: https://github.com/Soul-AILab/SoulX-Singer
Upstream copyright: Soul-AILab and contributors.
Upstream license: Apache License 2.0 (the same license text distributed with BDF Studio).
The upstream repository at that commit has no separate `NOTICE` file.

BDF Studio uses this snapshot only as a validation fallback when the live external
SoulX-Singer checkout is not present, so dictionary pronunciation choices are not
written as render-breaking syllable tokens. Runtime validation prefers the live
checkout's phone set when available.

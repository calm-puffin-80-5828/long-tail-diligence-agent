# Long Tail tamper-evidence terminal demo (VHS).
# Regenerate:  vhs demo/tamper.tape        (needs vhs + ttyd + ffmpeg)
# The .cast next to this file is the copyable-text twin of the same run:
#   asciinema play demo/tamper.cast
Output demo/tamper.gif

Set Shell bash
Set FontSize 15
Set Width 1240
Set Height 760
Set Theme "Catppuccin Mocha"
Set TypingSpeed 28ms
Set PlaybackSpeed 1.15

Type "cd long-tail-diligence-agent" Sleep 400ms Enter
Sleep 600ms
Type "# 1. Where does the price number come from?" Sleep 500ms Enter
Type "python3 scripts/show_source.py price_usd" Sleep 700ms Enter
Sleep 2.2s
Type "# 2. Attack the bundle: 4 tamper classes, all must be refused" Sleep 500ms Enter
Type "python3 scripts/tamper_repro.py" Sleep 700ms Enter
Sleep 4.5s
Type "# clean bundle verifies; 4/4 tampers caught; renders refused (422)" Sleep 600ms Enter
Sleep 2.5s

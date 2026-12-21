# Terminal presentation layout

The console command parser remains in `ownerchef/console.py`. Terminal
presentation and optional video demos live in `ownerchef/visual/`: `ui` is
the terminal board, `cauldron` is the pixel renderer, and `split` and
`fullvideo` handle optional local playback. JSON CLI commands do not import
the playback modules. The GIF stays at `ownerchef/assets/cauldron.gif`.

Legacy `ownerchef.ui`, `ownerchef.cauldron`, `ownerchef.split`, and
`ownerchef.fullvideo` imports resolve to the same objects as the new paths.
Keep the aliases while downstream code still uses them. No controller,
verification or state format changes are involved.

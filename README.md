# MTG Receipt Machine

## Phone-hosted setup

The phone-hosted version serves the app and relay from one public HTTPS origin. Run `mtg-machine-server.py` as a long-lived Python web service behind a hosting provider's HTTPS proxy.

For Render, the included `render.yaml` configures a free Python web service. The relay uses Render's `RENDER_EXTERNAL_URL` automatically when `MTG_MACHINE_PUBLIC_URL` is not set. For other hosting providers, set `PORT` to the provided port and `MTG_MACHINE_PUBLIC_URL` to the site's HTTPS origin, for example `https://cards.example.com` (no path).

The service serves both the app and its `/api/*` routes, so they must remain on the same origin. It listens on `0.0.0.0` and uses only the Python standard library. The local `MTG_MACHINE_PORT` setting remains available when running without a hosting provider.

Open the HTTPS site on the printer-host iPhone in a browser that supports Web Bluetooth, such as Bluefy. Connect the BLE printer, create a lobby, and share the generated join link. Other players can open the link in their regular mobile browsers. Keep the host page in the foreground while playing; iOS may suspend background browser tabs.

The landing page separates **Start Lobby**, **Print Cards**, **Other Functions**, and **Testing Environment**. Creating a lobby displays a QR code for its join link; it is generated in the browser, and the link remains available to copy. **Print Cards** can search exact paper printings, tokens, and counters without creating a game. The phone-host can connect the printer from that page.

Render's free service sleeps after 15 minutes without inbound traffic and can take about a minute to wake. Since game and print-queue state is held in memory, a sleep or restart loses active lobbies and queued jobs. Use it for testing, keep the host page open during a game, and start a fresh lobby if the service restarts.

## Relay limitations

Lobby state is kept in process memory. Use one always-on server instance; scaling to multiple instances or restarting the service will lose active lobbies and queued print jobs. The relay allows up to 100 concurrent lobbies, expires idle lobbies after six hours, and removes ended lobbies after one hour.

Player decklists stay on player devices, but card data required for printing passes through the relay to the printer-host phone. The shared action feed does not include card names. The relay does not write request bodies to its access log, but hosted-service operators may still have access to data in transit or process memory.

The current local setup still works without these environment variables: run `py -3 mtg-machine-server.py` and open `http://localhost:8765/` on the printer computer.

## Art selection and preview

Art mode is enabled by default. The app looks up card names through Scryfall and uses the returned card's artwork. It tries each face's `art_crop` image first, then `normal`, `large`, and `small`, moving to the next available image if one fails to load. Art mode converts the selected image to grayscale and applies Atkinson error-diffusion dithering. Advanced image and printer controls are under **Testing Environment → Advanced Printer Settings**. The printer defaults are **Full detail** (203 dpi), 1-row raster commands, 20-byte no-response BLE writes, 1 ms delays between writes and raster writes, and a 1 ms pause after each raster command. These fast no-response settings have not been verified on the PT-210; earlier one-row/no-response settings coincided with text corruption, so BLE delivery reliability remains a hardware-testing concern rather than a confirmed diagnosis. The Full-DPI strip height can be changed to 1, 8, 12, 16, 24, or 48 rows, or one full-height raster command; the BLE method, chunk size, pacing, and strip pause are configurable there. The **Reset to printer defaults** button restores the requested settings. **Half detail** (about 101 dpi) remains available. Artwork tone controls are also in Advanced Printer Settings: shadow lift defaults to 32, and midtone gamma defaults to 0.48; its slider ranges from 0.20 to 1.40. A gamma below 1 brightens midtones before dithering, while 1 leaves the normalized tone unchanged. Lower gamma values lighten more, and both controls can be adjusted to tune the print.

The Testing Environment's **Advanced Printer Settings** page can print a general test pattern with horizontal bars, alternating one-pixel rows, a dithered gradient, vertical references, and numbered strip boundaries; it can also print the pattern twice in one job. The **Generate and verify raw 384×64 image** action displays the comparison bitmap before sending it and checks every pixel against its row-ID and stripe rules. It enables saving the exact 3,072-byte `.bin` file and printing that previewed image. The print action sends the same bytes twice: first as one 64-row raster command, then as eight 8-row commands. Rows carry 64 distinct Gray-code IDs and alternating stripe families; generation uses no dithering, scaling, or artwork processing, and does not change BLE settings. The software check also verifies both passes' 48-byte row widths, command heights, payload lengths, and byte-for-byte equality. The `#log` output records each raster command's row and byte boundaries, image dimensions and byte counts, selected BLE characteristic and write method, write count, and per-strip transmission time. Web Bluetooth does not provide a standard way to read the negotiated ATT MTU or printer-ready status; if a characteristic reports a maximum write size, the app enforces it, otherwise the chunk size is user-configurable. Auto mode preserves the app's prior behavior by preferring no-response writes when supported and using response writes otherwise; either method can be selected explicitly. Awaiting a no-response write does not prove that the printer processed the bytes. These software checks do not establish how PT-210 firmware advances between consecutive raster commands. No physical-printer result is confirmed, so the cause of the Full-DPI banding—and whether these settings resolve it—remains unverified until the diagnostic pattern and artwork are printed on the PT-210.

The optional **Try PT-210 adaptive-speed graphics** checkbox sends the vendor-specific `ESC ## SPSM 0x31` command around Full-detail raster images and restores `0x30` afterward. This command is experimental and not confirmed for every PT-210 firmware; it is off by default. The on-screen paper preview shows the rasterized artwork alongside the original; only the rasterized image is included in the print job.

The printer's **Test print** button fetches a random paper Magic card from Scryfall. To print a particular card, search by name on the **Print Cards** page, review the selected printing's card image and set details, then choose a printing to print. The preview updates as the selection changes. Token search likewise previews the selected token printing before it is sent to the printer. Art mode applies to these jobs as well.

## Player deck controls

The host chooses Regular, Commander, or Draft when creating a lobby; players cannot change the format. During a game, players use **Draw** or **Manipulate Deck** (Tutor, Return, add a card, Cascade, Undo, and Shuffle), with **Print Token** and **Counters & designations** as separate controls. Return selects from cards previously drawn and inserts one at the top, bottom, or a numbered position from either end. Undo restores the previous library/drawn-card state for the last deck action; it cannot undo a card already printed. Deck zones and undo history stay on the player's device. Draw, Tutor, Cascade casts, and token print requests send the needed card data through the relay; Return, Add card, and Undo events don't include card names, and the shared action feed reports generic actions.

## Card printings

Cards without a printing specified in the decklist resolve to their oldest paper printing on Scryfall. Decklists that include a set and collector number, such as `1 Sol Ring (CMM) 396`, use that exact printing. Players can also enable **Choose a printing on each Draw** to pick among the card's paper printings before sending it to the printer. **Resolve Cascade** checks the selected Cascade spell's mana value, reveals from the top until it finds an eligible nonland card, and offers to cast it for free or decline it. Uncast revealed cards are randomized onto the bottom. Scryfall mana values handle split cards, modal double-faced cards, and X costs.

The return dialog supports the top, bottom, Nth-from-top, and Nth-from-bottom positions; out-of-range numbers clamp to the nearest end. **Add card to library** searches Scryfall by name and can mark outside cards as borrowed so they are removed from the tracked deck when the game ends. **Counters & designations** prints +1/+1, +5/+5, +10/+10, or custom integer +X/+Y counters; designation slips for Monarch, the Initiative, City's Blessing, Day, and Night; and named Role tokens. Its **Print player state** action makes a slip for poison, energy, experience, selected designations, and editable custom status or Role rows. It does not include life total.

## Other functions

Open **Other Functions** to print an uploaded photo or a daily digest of New York Times homepage headlines and brief summaries from its public RSS feed. Photo prints have optional title and subtext fields; date/time and GPS metadata can also be included when selected and present in the image's EXIF metadata. The photo and metadata are read locally and are not sent to the server. The app does not reproduce full newspaper articles.

## Commander deck setup

The host selects Commander mode when creating the lobby. Players then enter the full 100-card decklist, including the commander(s), and enter one commander name plus an optional second commander. The app checks that the deck has exactly 100 cards, the selected commander(s) are in the list and Commander-legal according to Scryfall, the deck follows singleton and color-identity rules (with basic-land and "any number" exceptions for singleton), and two commanders have a recognized partner pairing. Cards not found by Scryfall prevent a Commander deck from joining because the checks cannot be completed reliably.

Commander support here covers deck setup only; it does not track life totals, commander damage, or the command zone.

## Draft

The host chooses a draft format and enters a Scryfall set code before creating the lobby. Generated packs are approximate: Scryfall search results do not include official booster collation. Each pack contains 10 commons, 3 uncommons, 1 rare/mythic, and 1 basic land. Draft picks and pools stay private; the shared action feed does not reveal card names.

- **Booster Draft (8 players):** three packs per player, passing left, right, then left; 45 picks per player.
- **Winston Draft (2 players):** six packs are shuffled into a 90-card stack. Players alternate turns, inspecting three accumulating piles in order; take a pile or pass and add a card to it. Passing all three takes a card from the stack. When the stack runs out, players must take any non-empty pile they reach.
- **Pick-Two Draft (4 players):** three packs per player, passed left, right, then left. Players select two cards per turn, or the one card remaining in a pack.

After drafting, each player builds a 40-or-more-card deck from their private pool and may add basic lands by color. Draft picks and pool entries show card images without adjacent card text. Each pool card can be marked **Confirm**, **Consider**, or **Reject**; only Confirmed cards enter the submitted deck, and all three states can be changed before submission. The builder shows devotion counts from colored mana symbols on confirmed permanent cards (the official devotion rule); basic lands do not add devotion. Players can export the current selection as `mtg-draft-decklist.txt`; its card lines include set and collector numbers where available, and can be pasted into a Regular-mode lobby's decklist field.

After a Draft game, the host can use **Start new game** to reopen deck building from the same private pools. Each player's previous selection and basic-land counts are restored; unselected cards are marked Considered, and players can revise and resubmit before the host starts the next game.

### Beta test the deck builder

Use **Beta test deck builder** in the host view to simulate a complete eight-player Booster Draft from the entered set code and open one 45-card pool directly in the deck builder. No lobby or player accounts are created. The builder's decisions, devotion, basic-land counts, and 40-card validation work as usual; submitting only displays a local test confirmation and does not send a deck to the relay.

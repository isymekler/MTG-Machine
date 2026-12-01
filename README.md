# MTG Receipt Machine

## Phone-hosted setup

The phone-hosted version serves the app and relay from one public HTTPS origin. Run `mtg-machine-server.py` as a long-lived Python web service behind a hosting provider's HTTPS proxy.

For Render, the included `render.yaml` configures a free Python web service. The relay uses Render's `RENDER_EXTERNAL_URL` automatically when `MTG_MACHINE_PUBLIC_URL` is not set. For other hosting providers, set `PORT` to the provided port and `MTG_MACHINE_PUBLIC_URL` to the site's HTTPS origin, for example `https://cards.example.com` (no path).

The service serves both the app and its `/api/*` routes, so they must remain on the same origin. It listens on `0.0.0.0` and uses only the Python standard library. The local `MTG_MACHINE_PORT` setting remains available when running without a hosting provider.

Open the HTTPS site on the printer-host iPhone in a browser that supports Web Bluetooth, such as Bluefy. Connect the BLE printer, create a lobby, and share the generated join link. Other players can open the link in their regular mobile browsers. Keep the host page in the foreground while playing; iOS may suspend background browser tabs.

Render's free service sleeps after 15 minutes without inbound traffic and can take about a minute to wake. Since game and print-queue state is held in memory, a sleep or restart loses active lobbies and queued jobs. Use it for testing, keep the host page open during a game, and start a fresh lobby if the service restarts.

## Relay limitations

Lobby state is kept in process memory. Use one always-on server instance; scaling to multiple instances or restarting the service will lose active lobbies and queued print jobs. The relay allows up to 100 concurrent lobbies, expires idle lobbies after six hours, and removes ended lobbies after one hour.

Player decklists stay on player devices, but card data required for printing passes through the relay to the printer-host phone. The shared action feed does not include card names. The relay does not write request bodies to its access log, but hosted-service operators may still have access to data in transit or process memory.

The current local setup still works without these environment variables: run `py -3 mtg-machine-server.py` and open `http://localhost:8765/` on the printer computer.

## Art selection and preview

Art mode is enabled by default. The app looks up card names through Scryfall and uses the returned card's artwork. It tries each face's `art_crop` image first, then `normal`, `large`, and `small`, moving to the next available image if one fails to load. Art mode converts the selected image to grayscale, adjusts contrast and exposure, sharpens it, and dithers it for the thermal printer. In the on-screen paper preview, the receipt is rendered at full width with the original artwork displayed alongside it; the original is not included in the print job.

The printer's **Test print** button fetches a random paper Magic card from Scryfall and sends its normal card receipt through the selected printer or on-screen preview. Art mode applies to this test as well.

## Player deck controls

The host chooses Regular, Commander, or Draft when creating a lobby; players cannot change the format. During a game, players use **Draw** or **Manipulate Deck** (Tutor, Return, Undo, and Shuffle), with **Print Token** as a separate control. Return selects from cards previously drawn and inserts one at a chosen position, where 1 is the top. Undo restores the previous library/drawn-card state for the last deck action; it cannot undo a card already printed. Deck zones and undo history stay on the player's device. Draw, Tutor, and token print requests send the needed card data through the relay; Return and Undo events don't include card names, and the shared action feed reports generic actions.

## Card printings

Cards without a printing specified in the decklist resolve to their oldest paper printing on Scryfall. Decklists that include a set and collector number, such as `1 Sol Ring (CMM) 396`, use that exact printing. Players can also enable **Choose a printing on each Draw** to pick among the card's paper printings before sending it to the printer.

## Commander deck setup

The host selects Commander mode when creating the lobby. Players then enter the full 100-card decklist, including the commander(s), and enter one commander name plus an optional second commander. The app checks that the deck has exactly 100 cards, the selected commander(s) are in the list and Commander-legal according to Scryfall, the deck follows singleton and color-identity rules (with basic-land and "any number" exceptions for singleton), and two commanders have a recognized partner pairing. Cards not found by Scryfall prevent a Commander deck from joining because the checks cannot be completed reliably.

Commander support here covers deck setup only; it does not track life totals, commander damage, or the command zone.

## Draft

The host chooses a draft format and enters a Scryfall set code before creating the lobby. Generated packs are approximate: Scryfall search results do not include official booster collation. Each pack contains 10 commons, 3 uncommons, 1 rare/mythic, and 1 basic land. Draft picks and pools stay private; the shared action feed does not reveal card names.

- **Booster Draft (8 players):** three packs per player, passing left, right, then left; 45 picks per player.
- **Winston Draft (2 players):** six packs are shuffled into a 90-card stack. Players alternate turns, inspecting three accumulating piles in order; take a pile or pass and add a card to it. Passing all three takes a card from the stack. When the stack runs out, players must take any non-empty pile they reach.
- **Pick-Two Draft (4 players):** three packs per player, passed left, right, then left. Players select two cards per turn, or the one card remaining in a pack.

After drafting, each player builds a 40-or-more-card deck from their private pool and may add basic lands by color. Every drafted card shows its full face text and can be marked **Confirm**, **Consider**, or **Reject**; only Confirmed cards enter the submitted deck, and all three states can be changed before submission. The builder shows devotion counts from colored mana symbols on confirmed permanent cards (the official devotion rule); basic lands do not add devotion. Players can export the current selection as `mtg-draft-decklist.txt`; its card lines include set and collector numbers where available, and can be pasted into a Regular-mode lobby's decklist field.

After a Draft game, the host can use **Start new game** to reopen deck building from the same private pools. Each player's previous selection and basic-land counts are restored; unselected cards are marked Considered, and players can revise and resubmit before the host starts the next game.

### Beta test the deck builder

Use **Beta test deck builder** in the host view to simulate a complete eight-player Booster Draft from the entered set code and open one 45-card pool directly in the deck builder. No lobby or player accounts are created. The builder's decisions, devotion, basic-land counts, and 40-card validation work as usual; submitting only displays a local test confirmation and does not send a deck to the relay.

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

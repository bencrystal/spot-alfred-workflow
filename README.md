# Spot — Spotify for Alfred

Search Spotify and control playback from Alfred without bringing the Spotify app forward. Playback goes through the Spotify Web API to the Spotify app already running on your Mac, so your current window never loses focus.

## Setup

Spotify's Web API requires that each person uses their own (free) developer app, and since February 2026 the account that creates it must be Spotify Premium.

1. Open the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard), click **Create app**, and give it any name and description.
2. Under **Redirect URIs** add `http://127.0.0.1:15298/callback` and save.
3. Copy the app's **Client ID** into the Workflow's Configuration. The Client Secret is optional.
4. In Alfred, type `spot login` and press <kbd>↩</kbd>. Your browser opens once so you can approve the connection.

The workflow runs on the `python3` that ships with macOS (Apple's Command Line Tools) and needs no other software.

## Usage

Search artists, albums, songs, and playlists via the `spot` keyword. Your own playlists show up first.

![Searching Spotify for underscores](images/search.png)

* <kbd>↩</kbd> Play in order.
* <kbd>⌘</kbd><kbd>↩</kbd> Shuffle.
* <kbd>⌥</kbd><kbd>↩</kbd> Show in the Spotify app.
* <kbd>⇧</kbd><kbd>↩</kbd> Save to your library (like a song, save an album or playlist, follow an artist).
* <kbd>⌃</kbd><kbd>↩</kbd> Add the song to the queue.
* <kbd>⌘</kbd><kbd>C</kbd> Copy the Spotify link.

Narrow the search by starting with `a` (artists), `al` (albums), `pl` (playlists), or `t` (songs): `spot al wallsocket`.

Alternatively, shuffle an artist, album, or playlist via the `shuf` keyword. The search is the same, but <kbd>↩</kbd> shuffles and <kbd>⌘</kbd><kbd>↩</kbd> plays in order.

![Shuffling a playlist](images/shuffle.png)

Type `spot` on its own to see what is playing and the transport controls.

![Now playing with playback controls](images/controls.png)

* <kbd>↩</kbd> Play or pause.
* <kbd>⌘</kbd><kbd>↩</kbd> Next track.
* <kbd>⌥</kbd><kbd>↩</kbd> Show the current track in Spotify.
* <kbd>⇧</kbd><kbd>↩</kbd> Add the current track to Liked Songs.

The controls are also keywords of their own, so `spot next`, `spot prev`, `spot pause`, `spot play`, `spot shuffle`, `spot repeat`, `spot like`, `spot liked`, `spot vol 40`, and `spot mute` each run as soon as you press <kbd>↩</kbd>.

Move playback to another Spotify Connect speaker via `spot dev`.

![Choosing a Spotify Connect device](images/devices.png)

Configure the Hotkey for faster triggering. The `spot` and `shuf` keywords can be changed in the Workflow's Configuration.

## How it works

* Search and playback use the [Spotify Web API](https://developer.spotify.com/documentation/web-api) with your own developer app, so nothing is shared with a third party.
* Playback is sent to the Spotify app on your Mac over Spotify Connect, which is why the app never steals focus. If that is not possible (no Premium, or the app is not available as a device) the workflow falls back to AppleScript and hands focus back to the app you were in.
* Liked Songs always plays through AppleScript, because the Web API cannot play that collection.
* Login uses PKCE and is stored in the workflow's data folder. `spot logout` forgets it.
* Album art is cached in the workflow's cache folder after the first search.

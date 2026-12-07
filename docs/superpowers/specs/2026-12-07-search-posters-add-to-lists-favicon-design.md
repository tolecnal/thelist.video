# Search posters, add-to-lists, favicon — design

Date: 2026-12-07. Extends `2026-12-06-thelist-movie-design.md` (thelist.video).

## Why

Testing on dev.thelist.video showed three gaps:
- Search results and freshly added list items show grey placeholders even after their poster has been downloaded.
- Adding a movie means opening each list's editor and searching again.
- The browser tab has no icon.

## Goals

1. **Posters appear without a reload:**
   - List items, search results and add-to-list results show the real poster as soon as the worker has it.
   - Search hits for movies nobody has added yet show TMDB's small thumbnail, served from our own domain.
2. **Add a search hit to one or more of your lists in place:**
   - From the main search results and from the movie page.
   - Add-only. Lists that already have the movie show as done.
3. **A clapperboard favicon** in the brand red, for browsers and phone home screens.

## Non-goals and anti-goals

- **Browsers never contact TMDB.** No hotlinked images, and the CSP stays `img-src 'self' data:`.
- **No removing from the search page.** Removing stays in the list editor, so a stray click can't delete a movie with its chosen poster and note.
- **No new poster sizes or formats for list posters.** The image pipeline stays as it is.

## Approaches (chosen marked)

**Search hit thumbnails:**
- **Server fetches and caches thumbnails (chosen).** One small TMDB image per movie, downloaded by the worker, served by Caddy. It costs TMDB budget, about 20 calls per new results page; repeat searches cost nothing.
- Placeholder until someone adds the movie. Rejected: search stays mostly imageless.
- Hotlinking `image.tmdb.org`. Rejected: it leaks visitors to TMDB and breaks the CSP.

**Add-to-lists control:**
- **Add-only checklist (chosen).**
- Toggle checklist. Rejected: accidental removals.

**Placement:**
- **Search results and movie page (chosen).** Both share one component.

## Design

### 1. Posters refresh themselves

- A pending poster renders as the placeholder plus an HTMX poll: `hx-get` every 3 s, at most 20 polls.
- The poll replaces just that `<picture>`/placeholder with the poster fragment once it is `ready`, or once it has `failed`. A failed poster keeps the placeholder and stops polling.
- One endpoint serves this: `GET /posters/<poster_id>/?w=<width>`.
  - It returns the same markup as `{% poster_picture %}`.
  - It reveals nothing private: a poster belongs to a movie, not a list.
  - It falls under the general page-view rate limit.

### 2. Search thumbnails

- The cached search rows gain `poster_path` (cache key `v2`).
- For a hit with no local movie, and a hit whose movie has no ready default poster:
  - The result shows `/media/thumbs/<tmdb_id>.webp` when that file exists.
  - Otherwise it shows a placeholder and a worker job `catalog.fetch_thumb(tmdb_id, poster_path)` is queued. It has a queueing lock per tmdb_id and a lower priority than list poster downloads.
- **The job:**
  - Downloads `w154` through the token-free image client and the image breaker.
  - Re-encodes it to WebP with metadata stripped, keeping the same pixel cap as posters.
  - Writes it atomically under `media/thumbs/`.
- The results fragment polls itself (same request with `poll=1`) every 2 s while any row is pending, at most 10 times. The search itself is cached, so a poll costs no TMDB call.
- Only a `poster_path` that TMDB itself returned for that search is ever fetched. The job takes it from the cached search row, never from the client.
- A weekly job deletes thumbnails older than 30 days; they are fetched again on demand.
- Once a movie is added, its real poster (the existing pipeline) replaces the thumbnail.

### 3. Add to lists

- Signed-in users with at least one list see an "Add to list" button on each main search result and on the movie page.
- **The menu:**
  - It loads on open: `GET /movies/<tmdb_id>/my-lists/`.
  - It lists the user's lists, newest first, each as a checkbox with its title and visibility.
  - Lists that contain the movie are ticked and disabled ("In this list").
- **Ticking a box:**
  - It posts `tmdb_id` to `POST /lists/<short_id>/items/quick-add/`.
  - That view imports the movie if needed, as the existing add does, and calls `add_movie`.
  - It returns the updated row: ticked and disabled, or an inline error ("This list is full", the rate-limit message, "TMDB is busy").
- **Rules shared with the existing add:**
  - It is owner-only.
  - The write rate limit and the max-items-per-list limit apply.
  - Adult titles are refused.
  - The list's `updated_at` and its OG image follow the existing add.
- **Without JavaScript:** the button is a link to the movie page, where the menu works as a plain form with one submit per list.
- **Accessibility:** the button has `aria-expanded`, the menu is a labelled group of checkboxes, focus moves into the menu, and Esc closes it.

### 4. Favicon

- `static/img/favicon.svg`: a clapperboard in brand red (`oklch(0.56 0.21 20)`, written as a hex fallback), with a light outline so it reads on dark tabs.
- `favicon.ico` (16 + 32 px) and `apple-touch-icon.png` (180 px) are drawn from the same geometry by `bin/make_favicons.py` (Pillow; no SVG renderer is needed) and committed.
- `base.html` links all three, and `/favicon.ico` is served at the root, since browsers ask for it there.

## Left to the builder

- Exact markup and Tailwind classes, following the existing templates.
- The poll attributes, as long as polls stop when nothing is pending.
- The thumbnail placeholder look.

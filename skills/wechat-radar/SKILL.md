---
name: wechat-radar
description: Follows WeChat Official Accounts (微信公众号) for the user and turns their new posts into a short, personalised daily digest - fetches what the followed accounts published recently, scores each article against the user's interests, removes ads and duplicates, and recommends the few worth reading with reasons. Use when the user asks what their WeChat public accounts posted today or this week ("今天公众号有什么值得看的", "公众号日报", "帮我筛一下公众号"), wants a WeChat reading digest or newsletter, or wants to follow, unfollow or list accounts on their WeChat watchlist.
summary: A personal daily digest of the WeChat Official Accounts you follow. It fetches their new posts, scores them against your interests, drops ads and duplicates, and tells you which few are worth reading and why.
version: 1.0.0
tags: [wechat, weixin, chinese, newsletter, digest, research, reading]
keywords: [wechat digest, 公众号日报, 微信公众号, wechat official accounts, daily digest, newsletter, content curation, chinese tech news]
use_cases:
  - Get a morning digest of the best new articles from the WeChat accounts you follow
  - Track what a set of industry accounts published this week, without opening WeChat
  - Build a personal WeChat reading list ranked by your own interests
---

# wechat-radar

People who follow dozens of WeChat Official Accounts can't keep up with them. This skill
checks the accounts on the user's watchlist, reads the new posts, and recommends the few
that are worth this user's time.

The script (`wechat_radar.py`, next to this file) does the fetching. **You** do the judging:
scoring, filtering and writing the digest, following the rules below. No AI API key, push
service or extra package is needed. Python 3.8+ only.

## Setup (once)

1. **Check the state:** `python3 wechat_radar.py status`
2. **Log in.** WeChat only lists an account's posts to a logged-in Official Account
   manager, so the user needs their own Official Account (a free personal subscription
   account is enough; it never has to publish anything). Tell the user a QR code is about
   to open, then run:
   ```bash
   python3 wechat_radar.py login
   ```
   Allow this command 3 minutes. The user scans the code with WeChat and confirms on the
   phone. The login is saved on their machine only and lasts a few days; when it expires,
   the script says so and you run `login` again.
3. **Build the watchlist.** Ask which accounts they want to follow, then:
   ```bash
   python3 wechat_radar.py add "机器之心" "晚点LatePost" "少数派"
   ```
   If several accounts match a name, the script lists them: show the list to the user and
   add the right one with `add "NAME" --pick N`. Add at most about 10 names per run.
   If the user has no list yet, ask for their field and suggest well-known accounts in it.
4. **Write the interest profile.** Ask three short questions: what they do, which topics
   they want, and what they don't want to see. Save the answers in their own words to
   `~/.config/wechat-radar/profile.md`. Read this file before every digest.

Other commands: `list`, `remove "NAME"`, `search "NAME"`, `logout`.

## Making a digest

```bash
python3 wechat_radar.py fetch --hours 24 --text
```

Allow this command up to 10 minutes for a long watchlist (about 2 seconds per account plus
1 second per article). Options:

| Option | What it does |
|---|---|
| `--hours N` | Look back N hours (default 24, at most 168) |
| `--since-last` | Everything since the last fetch that checked the whole watchlist without errors (at most 7 days back; the first time it uses `--hours`) |
| `--only "A,B"` | Check only these accounts. Doesn't move the `--since-last` mark |
| `--text` | Include each article's text, cut to `--max-chars` (default 3000; `0` = all) |
| `--per-account N` | Show at most N posts per account (default 20). If there are more, the script says how many it left out |
| `--json` | JSON output |

If an account fails or WeChat's rate limit stops the run, the script says which accounts
were not checked and keeps the `--since-last` mark where it was, so nothing is skipped
next time.

Then:

1. **Drop obvious ads.** Skip a post when it is clearly selling: a limited-time discount,
   a "free course / template / toolkit" lead magnet, or a very short post that is mostly
   links. When in doubt, keep it and let the score decide.
2. **Merge duplicates.** When several accounts cover the same news, keep the one with the
   most substance and mention that others covered it too.
3. **Score each remaining post from 1 to 10** on four things, using the profile:
   - Relevance to this user's interests (counts double)
   - Depth: original insight, first-hand experience, real analysis
   - Information density: substance versus padding
   - Actionability: could it change a decision or what the user does next (counts double)

   The score is the weighted average. Judge from the article text; if the script says the
   text couldn't be read, judge from title and summary and say so.
4. **Recommend at most 12 posts scoring 5 or more**, best first. Fewer is better than
   padding: on a quiet day, say that nothing cleared the bar and list the two closest.
5. **Write the digest in the user's language:**
   - Two or three sentences on what stands out today.
   - For each pick: the title as a link, account, score, one sentence on why it matters
     to *this* user, and two or three takeaways from the text.
   - One closing line: how many posts were checked, how many were skipped as ads or
     duplicates, and any accounts the script couldn't check.

Never invent an article, a quote or a takeaway. Everything in the digest must come from
the script's output.

## Getting better over time

After a digest, ask which picks were useful and which weren't. Add what you learn to
`~/.config/wechat-radar/profile.md` as short notes ("wants more: …", "skip: …"), so the
next digest fits better. If the user never reads an account's posts, suggest removing it.

To get the digest every day, the user can ask their agent to schedule "make my WeChat
digest" each morning, if their agent supports scheduled tasks.

## When something goes wrong

| Script says | What to do |
|---|---|
| "not logged in" / "login has expired" | Run `login` again and ask the user to scan |
| "doesn't manage any Official Account" | The user must register a free personal Official Account first, then log in |
| "limiting requests … freq control" | WeChat's rate limit. Use what was fetched, tell the user, and don't retry for an hour or two |
| "several accounts match" | Show the list and let the user choose (`--pick N`) |
| "couldn't read the full text" | Judge that post from its title and summary |

## Limits the user should know

- This uses the search that the Official Account admin site offers to its own logged-in
  users. It is not an official public API: WeChat limits how often it can be used and may
  change it. Keep the watchlist to a few dozen accounts and fetch once or twice a day.
- It lists public posts only: no read counts, no comments, no followers-only content.
- The login belongs to the user's own Official Account. Never ask for their WeChat
  password; the QR scan is the only login step.

## Privacy

The script contacts only `https://mp.weixin.qq.com` and never follows a redirect while
the login cookie is attached. The login session is stored on the user's machine in
`~/.config/wechat-radar/session.json` (on macOS and Linux, readable by that user only)
and is never printed; `logout` deletes it. Article pages are fetched without the login
cookie.

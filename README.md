# 🪑 Baithak: the seating plan that listens

**400 guests. 44 tables. One Nani who can’t sit near the door.**

Every family has unspoken seating rules: grandparents away from the draught and near the heaters, a wheelchair that needs room and a step-free path, two uncles who must never share a table, a family that must sit together. Baithak lets the organiser say those rules out loud in plain words (English, Hindi or Hinglish), produces a plan that respects them and explains itself, and when a family RSVPs at the last minute it re-seats with the **fewest people moved**.

Built for AWS x WeMakeDevs Winter Hacks (idea: *Shaadi Seating Solver*).

## What makes it work
- **A real solver, not a prompt.** Hard rules (capacity, draught, wheelchair access, keep-apart) and soft wishes (families together, elders by the heaters) go into a cost model. A greedy start plus simulated annealing with incremental per-table costs finds a plan in about 6 seconds in Lambda.
- **AI where it’s honest.** Amazon Bedrock only turns free-text notes into structured rules. The organiser sees every rule as a chip and can remove it before anything is seated. Names it can’t match are reported, never guessed.
- **Minimal-change re-seating.** On a late RSVP, every existing guest gets a “move penalty”, so the solver keeps people where they are unless a hard rule forces a change. The UI shows exactly who moved.
- **Proof, not claims.** Each plan is compared against plain alphabetical seating on the same rules.
- **Guests get a “find your table” link** (saved in DynamoDB).

Test run on 400 generated guests: 0 rules broken (alphabetical seating breaks 9), late RSVP of 6 guests moved 0 existing guests.

## Architecture
```mermaid
flowchart LR
  B[Browser on AWS Amplify] -->|HTTPS| L[AWS Lambda Function URL]
  L -->|notes to rules| BR[Amazon Bedrock]
  L -->|solver: greedy + annealing| L
  L <--> D[(Amazon DynamoDB)]
```

## AWS services
Lambda (solver and API) · Bedrock (understands notes) · DynamoDB (shareable plans) · Amplify (hosting)

---

# BUILD GUIDE (delete before the final commit if you like)

## 0. First 10 minutes
1. Open the hackathon page and **note the exact deadline**. Plan to submit an hour early.
2. Create a public GitHub repo; commit these 3 files now. Commit again after each step below.

## 1. AWS setup (region: Asia Pacific (Mumbai) ap-south-1)

**DynamoDB:** create table `Baithak`, partition key `pid` (String), on-demand.

**Bedrock (only for “Understand my notes”)**
1. Bedrock console → Model catalog → pick a text model (an Amazon Nova model is fine; it just reads notes). Test one Hinglish sentence in the Playground.
2. Copy its **Model ID or inference profile ID** (cross-region ones start with a prefix such as `apac.` or `us.`).
3. If nothing is usable in Mumbai, set `BEDROCK_REGION=us-east-1` and a `us.` profile ID. Only guest names and notes go there. Mention this in the writeup.
4. If Bedrock gives you trouble, the app still works: use the manual “Add rule” row instead.

**Lambda**
1. Create function `baithak-api`, **Python 3.12**, paste `lambda_function.py`, Deploy.
2. Configuration → General: **Timeout 1 minute**, **Memory 1024 MB** (more memory = faster solver).
3. Environment variables: `TABLE` = `Baithak`, `MODEL_ID` = the ID you copied, optional `BEDROCK_REGION`.
4. Permissions → role → attach `AmazonDynamoDBFullAccess` and `AmazonBedrockFullAccess` (broad on purpose for the hackathon; say in the writeup that tightening to least-privilege is next).
5. Function URL → Create → Auth **NONE** → Configure CORS: origin `*`, methods `POST`, headers `content-type`. Copy the URL.

## 2. Frontend
1. In `index.html` replace `PASTE_YOUR_LAMBDA_FUNCTION_URL_HERE` with the Function URL.
2. Open the file in Chrome. Click **Load demo wedding**, **Understand my notes**, then **Seat everyone**.
3. Check the stats cards show “0 rules broken”, tap a table, search “Venkat”.
4. Try the late RSVP with **Fill demo**.
5. **Get shareable link**, open it in a new tab (should show the plan with a search box).

## 3. Deploy on Amplify
Zip **only** `index.html` (at the zip root) → Amplify → Deploy without Git → upload → open the live URL and repeat step 2.

## 4. Demo video (target 2:40, hard limit 3:00)
Screen recording only (Win+G Game Bar or OBS). Add voice-over or on-screen captions. Upload to YouTube **unlisted** and check it opens signed-out. Judges only score what’s in the video.

| Time | Show | Say |
|---|---|---|
| 0:00–0:20 | The demo notes text, then the empty hall | Every wedding has unspoken rules: Nani can’t sit by the door, two uncles can’t share a table. Today this lives in one aunt’s head and a spreadsheet. |
| 0:20–0:50 | Click **Understand my notes**: rule chips appear | Say it in your own words. Bedrock turns it into rules you can review and remove. |
| 0:50–1:30 | **Seat everyone**, then the stats cards and the floor plan, tap Nani’s table | 400 guests in six seconds. 0 rules broken versus 9 for alphabetical seating. Here’s why Nani is here. |
| 1:30–2:05 | Late RSVP: **Fill demo**, re-seat, show the diff | A family of six arrives. Almost nobody moves, and you can see exactly who did. |
| 2:05–2:30 | AWS console: Lambda function and Function URL, DynamoDB item, Bedrock, Amplify app | Lambda runs the solver, DynamoDB stores shareable plans, Bedrock reads the notes, Amplify hosts it. |
| 2:30–2:40 | Open the share link on your phone, search a name | Guests find their own table. |

## 5. Writeup template
**Problem.** Wedding seating is a constraint puzzle that families solve by memory and arguments. Last-minute RSVPs force everything to be redone.
**What I built.** Baithak: describe the rules in plain words, get a seating plan that respects them and explains itself, and re-seat with minimal changes when someone RSVPs late. Guests get a “find your table” link.
**The hard part.** A cost-based solver (hard rules plus soft wishes, simulated annealing with incremental table costs) and minimal-change re-seating using a move penalty. Compared against alphabetical seating on the same rules.
**Where AWS fits.** Lambda (solver and API), Bedrock (turn free-text notes into reviewable rules), DynamoDB (saved plans and share links), Amplify (hosting). All shown in the demo video.
**Honest limits.** One venue layout is hard-coded in `lambda_function.py` (easy to change); IAM is broad for the hackathon; the AI only suggests rules, a human approves them.
**AI tools used.** <list yours, e.g. Claude for code scaffolding, testing and debugging>.
**Built during the event.** See the commit history.

## 6. Troubleshooting
| Symptom | Fix |
|---|---|
| “Failed to fetch” | Function URL CORS not set, or the URL in `index.html` is wrong |
| 403 on the Function URL | Auth type must be NONE; check the resource policy allows `lambda:InvokeFunctionUrl` |
| Timeout on “Seat everyone” | Raise Lambda timeout to 1 minute and memory to 1024 MB |
| “Understand my notes” fails | Check `MODEL_ID` and `BEDROCK_REGION`; or use manual rules |
| `AccessDenied` | Role missing the DynamoDB or Bedrock policy |
| Share link says “Plan not found” | Table name or key mismatch (`pid` must be a String) |

## 7. Prompts to reuse
- “Here is my Lambda CloudWatch error: <paste>. Code: <paste>. Explain and give the fixed code.”
- “My Bedrock Converse call fails with <error> for model <id> in region <region>. What do I change?”
- “Add a rule type ‘keep near’ (soft) to this solver without breaking the existing cost model.”
- “Improve this CSS for phones, keep it in one file.”

## 8. Submission checklist
- [ ] Repo public, no keys, commit history spans the event
- [ ] Live Amplify link works (including the share link)
- [ ] Video under 3:00, shows the rule chips, the stats, the late RSVP **and** the AWS console, opens signed-out
- [ ] Writeup lists AWS services, the hard part, and AI tools used
- [ ] Submitted once on the hackathon’s own form, well before the deadline

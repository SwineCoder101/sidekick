# Sidekick: Product Specification

H Company hackathon build · 28 November 2026 · Phone-first revision

> This revision replaces the earlier tablet and wake-phrase design. Margaret now uses an ordinary phone call. The screen that remains is a dashboard for the demo audience, not for her.

## 1. Summary

Sidekick books a GP appointment over a phone call for someone who cannot navigate websites. The caller speaks, H Company computer-use agents do the browsing and form-filling, and Sidekick says what it is doing and asks before it commits.

- **Problem:** Age UK counts 2.4 million UK over-65s (19%) who go online less than once a month or never ([Age UK briefing, July 2025](https://www.ageuk.org.uk/siteassets/documents/reports-and-publications/reports-and-briefings/switched-off/internet-use-statistics-july-2025.pdf)), while appointment booking keeps moving online.
- **Hackathon slice:** one job done end to end, booking a private GP appointment by phone.
- **Why computer agents:** clinic sites have no shared API. An agent that reads and operates the same pages a person would is the only way to cover them.
- **Pitch line:** "Margaret can't use a website. She can ring Sidekick, and Sidekick uses it for her."

## 2. Target user

Sidekick serves two people. The persona details are illustrative.

| Who | Situation | What they need from Sidekick |
| --- | --- | --- |
| **Margaret, 78** (caller) | Lives alone. Comfortable on the phone, not on a computer. Logins, cookie banners and multi-step forms defeat her. Sometimes forgets details mid-task. | To ring one number, ask in her own words, answer simple questions, and end with a booked appointment she can trust. |
| **Sarah, her daughter** (trusted contact) | Lives elsewhere, works full time, currently makes bookings for her mother. | To set Sidekick up once, receive a copy of every booking, and know nothing is paid for or booked without a clear yes. |

The same service suits people with visual or motor impairments.

## 3. Scope

| In scope | Out of scope |
| --- | --- |
| Inbound phone call to one Sidekick number | Apps, smart speakers, wake phrases |
| Callback from Sidekick when results are ready | WhatsApp or Telegram channels |
| Booking a private GP appointment | NHS GP booking (needs NHS login) |
| Up to three nearby clinics compared by slot, distance and price | Diagnosis, triage or medical advice |
| Booking completed by an H agent on a clinic site | The agent entering card details |
| Spoken confirmation, plus email and text to Margaret and Sarah | Shopping, events, scam checks (later use cases) |
| A seeded demo profile, set up by the trusted contact | Production identity checks |
| A dashboard for the demo audience | Any screen Margaret must use |

## 4. User journey

```mermaid
flowchart LR
    A[Margaret rings Sidekick] --> B[She says what she needs]
    B --> C[Sidekick reads back the plan]
    C --> D[[H agents find nearby GPs]]
    D --> E[Questions and spoken recap]
    E --> F{Book it?}
    F -- no, change something --> E
    F -- yes --> G[[H agent books the slot]]
    G --> H[Confirmation by voice, email and text]
```

The two double-bordered steps are where H agents operate websites. The questions in step E are asked while the agents search, so the wait is filled. If the search outlasts the questions, Sidekick offers to ring back. "Stop" works at any point, and an emergency phrase ends the journey with advice to call 999.

## 5. Functional requirements

| ID | Stage | Requirement | Accepted when |
| --- | --- | --- | --- |
| FR-1 | Answer | Sidekick answers a call to its number and greets Margaret by name, recognised from her phone number. | Greeting starts within 3 seconds of pickup and states it is a computer assistant. |
| FR-2 | Unknown caller | A call from an unregistered number gets a polite explanation of how to sign up and no booking. | No profile data is spoken to an unknown number. |
| FR-3 | Ask | Margaret describes what she needs in free speech. | "Help me book an appointment" and "my knee has been hurting" both start the booking flow. |
| FR-4 | Understand | Anything other than GP booking gets a plain refusal. | An off-topic request gets "Today I can only help with GP appointments". |
| FR-5 | Read back | Before any agent runs, Sidekick says what it understood and what it will do, in two sentences at most. | No agent session starts before Margaret says yes. |
| FR-6 | Find GPs | Agents find up to three private GP clinics near her postcode with name, distance, next slot, price and phone number. | At least two options are returned, or Sidekick says it found none. |
| FR-7 | Fill the wait | While agents search, Sidekick asks its questions. It never leaves silence. | No gap longer than 8 seconds without speech during a search. |
| FR-8 | Q&A | One question at a time, five at most: day and time, in person or by phone, how far she can travel, an acceptable price, anything the doctor should know. | "I don't know" and "say that again" are both handled. |
| FR-9 | Recap | After each answer Sidekick gives a one-sentence recap of what it has so far. | The recap matches the session summary on the dashboard. |
| FR-10 | Present | Sidekick reads out up to three options, one sentence each: clinic, day and time, price. | Margaret can choose by name, by number ("the second one") or ask for a repeat. |
| FR-11 | Correct | "No, change the day" updates the summary and re-runs the search if needed. | New options reflect the change. |
| FR-12 | Callback | If results are not ready when the questions end, Sidekick offers to ring back and does so. | The callback arrives within 5 minutes and resumes where the call stopped. |
| FR-13 | Confirm | Sidekick reads back clinic, date, time, price and how it is paid. | Booking only proceeds on an explicit "yes, book it". |
| FR-14 | Book | The agent completes the clinic's booking form from her saved profile. | A booking reference or confirmation page is captured. |
| FR-15 | Confirm back | Sidekick speaks the confirmation, then sends an email and a text to Margaret and Sarah. | The message holds clinic, address, date, time, reference, price and how to cancel. |
| FR-16 | Fail safely | If a slot has gone or the form fails, Sidekick says so and offers the next slot or the clinic's phone number. | Sidekick never reports success without a reference. |
| FR-17 | Stop | "Stop" or "cancel" halts everything, including mid-sentence. | Agent sessions end within 5 seconds and nothing is submitted. |
| FR-18 | Dashboard | A demo dashboard shows the live transcript, the session summary, clinic options and each agent's task and result. | A viewer can follow the call without hearing it. |

## 6. Sign-up, consent and confidentiality

Margaret never fills in a form. Sarah sets Sidekick up once, and Margaret gives consent by voice.

**Assisted sign-up (done by the trusted contact)**

1. Sarah enters Margaret's name, date of birth, address and postcode, phone number and email.
2. Sarah adds herself as trusted contact with her own email and phone number.
3. On Margaret's first call, Sidekick explains in one sentence what it stores and who sees it.
4. Margaret says yes to continue. Her consent and its date are recorded.

**Confidentiality rules**

- What Margaret says about her health is sensitive personal data. Sidekick collects it only to pass to the clinic she chooses.
- The problem description is kept for the session and in the confirmation message, and nowhere else.
- Call audio is not retained. The transcript is deleted when the session closes, except in demo mode.
- Card details are never requested, spoken or stored.
- Sidekick recognises Margaret by her phone number and never reads her address or date of birth aloud in full.
- Sarah sees booking confirmations. She does not see the conversation unless Margaret agrees.
- Margaret or Sarah can ask for everything to be deleted.

For the hackathon, use a seeded demo profile with invented data. A real launch would need a data protection impact assessment and legal review.

## 7. Conversation design

- Short sentences, one idea each, at a slow speaking pace.
- One question at a time, and Sidekick repeats the answer back.
- No jargon: "a doctor near you", not "providers in your area".
- Options are limited to three and always given in the same order: clinic, day and time, price.
- After 8 seconds of silence, Sidekick prompts gently. It does not hang up on a pause.
- Every turn ends by saying what happens next.
- Margaret can interrupt at any time and Sidekick stops talking.
- Sidekick says it is a computer assistant at the start of every call.
- Callbacks come from the same number every time, with the same greeting.

## 8. Safety guardrails

| Risk | Rule |
| --- | --- |
| Medical advice | Sidekick records the problem in Margaret's own words and never suggests a cause, a diagnosis or a treatment. |
| Emergencies | Phrases such as chest pain, trouble breathing, signs of a stroke, heavy bleeding, a fall with injury, or thoughts of self-harm stop the booking. Sidekick tells her to hang up and call 999, or 111 if it is urgent but not life-threatening, and alerts Sarah. |
| Money | The agent never enters card details. Prefer clinics that take payment at the visit. Otherwise the payment step goes to Sarah as a link. |
| Unwanted bookings | Nothing is submitted without the FR-13 confirmation. The price is always spoken first. This is enforced in code, not left to the voice model. |
| False success | Sidekick reports a booking only when it holds a reference or confirmation page. |
| Impersonation | Sidekick never asks for card details, passwords or bank information, and says so in its first-call introduction, so a scam call posing as Sidekick is easier to spot. |
| Agent wandering | Agents work only on search results and clinic booking pages. They take the strictest cookie option and create no accounts beyond the booking itself. |
| Demo bookings | A live demo on a real clinic site creates a real appointment for an invented patient. Use a mock clinic site for the final submit. |

## 9. Use of H Company agents

Every step that touches a website is done by an H computer-use agent, and the audience should be able to watch it happen.

| Step | What the agent does | Why it needs computer use |
| --- | --- | --- |
| Find clinics (FR-6) | Searches for private GPs near the postcode and opens each clinic's site. One session per clinic, run in parallel. | Clinics publish no common API. |
| Read availability and price (FR-6) | Opens the booking widget, reads the next slots and the fee. | Slots sit behind interactive calendars. |
| Book (FR-14) | Selects the slot and fills the form from Margaret's profile. | Every clinic's form is different. |
| Verify (FR-14, FR-16) | Reads the confirmation page and returns the reference, or reports the failure. | Success is only visible on the page. |

Voice, conversation logic and messaging are not H components. See the technical specification for the full stack.

## 10. Demo script and success criteria

One unbroken phone call of about three minutes, on speaker, with the dashboard on the big screen.

1. Introduce Margaret in two sentences: 78, lives alone, cannot use a website.
2. Dial the Sidekick number from a mobile on speaker.
3. "My knee has been hurting and I need to see a doctor."
4. Sidekick reads back the plan. Margaret says yes.
5. The dashboard shows three agent sessions searching clinic sites while Sidekick asks its questions.
6. Margaret changes her mind about the day once. The summary updates.
7. Sidekick reads out the options. Margaret picks one.
8. Sidekick reads the final details and price. She says "yes, book it".
9. The dashboard shows the agent filling the booking form.
10. Sidekick speaks the confirmation. The text and email arrive on a second phone.

**Success criteria**

- The booking completes from the phone call alone.
- Call start to confirmation takes under four minutes.
- The spoken confirmation matches the booked slot.
- The agents' work is visible throughout.
- A recorded run is ready in case a live site, the phone signal or the network fails.

## 11. Open decisions

| Decision | Suggested default |
| --- | --- |
| Final booking step on a real clinic site or a mock? | Real sites for search and availability, a mock clinic site for the final submit. |
| How is a prepaid clinic fee handled? | Filter to pay-at-visit clinics for the demo. Describe the trusted-contact payment link as the next step. |
| Does Sarah approve before booking or only receive a copy? | Copy only for the demo, approval as a per-user option later. |
| Private or NHS? | Private for the build, NHS named as the goal once login can be delegated. |
| Inbound call, callback, or both in the demo? | Inbound for the main flow. Show the callback only if rehearsals prove it reliable. |
| Demo postcode? | A London postcode with several private GP clinics that offer online booking. |
| Is the name "Sidekick" final? | Open. |

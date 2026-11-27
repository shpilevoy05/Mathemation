# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

- Primary: a parent and their child in grades 10–11 who decide together how to prepare for the Russian Unified State Exam in profile mathematics. The parent pays and wants control and a clear answer to "are we on track"; the student has to want to study.
- Inside the product: the student (daily work), the parent (weekly report), the expert (part-2 review), the methodist and administrator (content and operations).

## Product Purpose

Mathemation is managed preparation for the profile mathematics exam: it measures what the student can do, plans the work up to the exam date, and shows honestly where the student is heading. Success is a student who knows what to do today and a family that knows whether the target score is reachable at the current pace.

## Positioning

Managed preparation instead of "a course for everyone": an entry diagnostic, a map of 260+ exam skills with prerequisites between them, a personal plan sized to the student's weekly hours and exam date, and an honest forecast of the score at the current pace (an interval, not a promise). Mistakes come back on a schedule; skipped days are redistributed, not piled up.

## Operating Context

- Study at home on a laptop or phone, typically 6–12 hours a week, from autumn to the exam in June.
- Russian-language product and audience; exam vocabulary ("первичные/тестовые баллы", номера заданий, первая и вторая часть).
- A no-registration demo exists: `/demo/` (student Аня, 11th grade, fictional) and `/demo/parent/` (her mother), with a guided tour; open self-registration at `/signup/`.

## Capabilities and Constraints

- Entry diagnostic: 38 part-1 tasks, up to three hours, can be paused.
- Knowledge map, track, weekly/daily plan, mistake backlog with spaced reviews, mock exams with expert review of part 2, score forecast and ceiling, parent weekly report, arena, leagues, cosmetics shop.
- Learning content comes strictly from the methodist's materials (WBS task bank, skill map, time norms).
- Payments are not live yet (mock provider); SMTP is not connected.

## Brand Commitments

- Name «Матемация»; logo (flame + Σ) only via `templates/partials/logo.html`.
- The existing design system in `static/css/app.css` (tokens, five themes, Onest/Manrope) and the project skill `matemacia-design-system` stay authoritative; no separate DESIGN.md until the owner decides to change the style.
- Russian product vocabulary: «пробник», «отработка», «траектория», «подзабылось», «при текущем темпе». Neutral, supportive tone.

## Evidence on Hand

- The live demo (`/demo/`, `/demo/parent/`) with real screens and synthetic data, labelled as an example.
- Telegram channel https://t.me/matemationege.
- Absent and must not be invented: testimonials, student results, user counts, methodist biography, prices beyond the pricing page, partner logos, press.

## Product Principles

1. Show the mechanism, not adjectives: diagnostic → map → plan → forecast.
2. Honesty over hype: the forecast is an interval at the current pace, never a guarantee.
3. Two readers at once: the parent needs control and a weekly answer, the student needs a short daily list.
4. Respect the time budget: the plan fits the hours the family chose.

## Accessibility & Inclusion

WCAG AA contrast in all five themes; layouts must work at 390 px wide.

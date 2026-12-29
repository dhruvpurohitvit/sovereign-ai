# Design plan: a professional look with some depth

**Status: a plan, nothing here is built.** Written on 30 December 2026 from the owner's wishes. To start, say: *"Build docs/DESIGN_PLAN.md, step 1"*.

## The goal

Sovereign should look like a finished product somebody designed, not like a page an AI made. It may have depth and move with the cursor. Work always comes first: chat stays fast and easy to read.

## What good sites do

Taken from [eight 3D sites compared by technique](https://www.utsubo.com/blog/best-threejs-websites-2026); the article was read, the sites themselves were not opened.

| Site | The idea | For us |
|---|---|---|
| Oryzo, Hubtown | **One** object with weight, and light that follows the cursor | Yes: the wheel on the start page |
| Shopify Editions, Sleep Well | Scrolling tells the story | Later, only for a public website |
| Cartier, Primland, Lacoste | Whole worlds and games | No: much work, and slow on a laptop that also runs the AI |

The lesson: one strong idea done cleanly, not many effects.

## The look

- **Background:** very light saffron at the top, white in the middle, very light green at the bottom, blending softly. A dark version uses the same three colours, deep and quiet.
- **The wheel:** 24 thin navy spokes, large, faint and partly outside the screen. It turns slowly and leans a few degrees towards the cursor. This is the "semi 3D".
- **The name:** "Sovereign AI" as a faint watermark in a lower corner, with "by Dhruv Purohit" small beside it. **Never on the colours and wheel together as a flag:** the Flag Code and the law on national honour forbid any writing on the Indian flag. So we use the colours as an inspiration, not a picture of the flag.
- **One accent colour:** navy. Saffron and green only for the background and small signs. The neon green goes.
- **Letters and icons:** one clean font for everything and one set of line icons. No emoji as icons.

## What makes it look not AI-made

No glow everywhere, no glass boxes inside boxes, no gradient text, no capital-letter labels over every title, no long number codes on the main screen. Pages get fewer boxes, more space and short, plain words.

**Navigation on the left** in five groups (Work, Models, Tools, People, Settings) replaces eleven names in one row.

## Movement

| What | How | Cost |
|---|---|---|
| Wheel leans to the cursor | CSS 3D, one small script | Almost none |
| Soft light follows the cursor on cards | CSS, one shared script | Almost none |
| Pages slide and fade into each other | Built into the browser (View Transitions) | None |
| Real 3D wheel on the sign-in page | Three.js, loaded only there | About 150 kB, step 4, optional |

All movement stops when the computer asks for less motion, when the window is hidden, and in the chat while an answer is written: the graphics card belongs to the model then.

## Steps, one pull request each

1. **Colours, letters, background, wheel, watermark.** Nearly all in `styles.css` and one small file. Biggest change for the least work.
2. **Navigation on the left and one set of buttons, cards, tables and icons.**
3. **Chat, Set-up and Proof pages** tidied up one by one, then the rest.
4. **Optional:** the real 3D wheel. If it does not look right or slows anything down, it is left out and steps 1 to 3 still stand alone.

**Saving tokens:** no new framework, no component library, change shared styles instead of every page, look at pictures of three pages per step instead of all of them, run the full tests once per step.

## Done when

Each page works on a phone and a desktop, with the keyboard, in light and dark, with enough contrast, and an answer is not slower than before.

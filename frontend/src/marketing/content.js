import { RENDER_CREDIT_COST } from "../lib/credits";

export const SITE_URL = "https://facelessforge.ethinx.solutions";

export const PAGE_TITLE =
  "FacelessForge — Post a faceless video every day, without a camera";

export const PAGE_DESCRIPTION =
  "Automated faceless YouTube channel: script, AI voiceover, stock footage, captions, and scheduled uploads — no filming required.";

export const HERO_TITLE = "Post a faceless video every day. Never pick up a camera.";

export const HERO_BODY =
  "You bring the topic. FacelessForge writes the script, records the voice, finds the footage, burns in captions, and uploads to your channel on your schedule.";

export const HERO_CAPTION = "One topic in. A finished video out.";

export const STAGES = [
  ["Script", "A hook and a full script, written from the topic you type."],
  ["Voice", "A natural voiceover, recorded for you."],
  ["Footage", "Licensed clips matched to every scene."],
  ["Captions", "Subtitles on the picture, with the sound checked."],
  ["Upload", "The finished video, sent to your channel."],
];

// Prices and allowances already shown on the public pricing page.
// A render costs RENDER_CREDIT_COST credits at any length (lib/credits.js).
export const PLANS = [
  {
    key: "basic",
    name: "Basic",
    priceMonthly: "$29",
    priceYearly: "$290",
    credits: 150,
    featured: false,
    features: [
      "150 credits a month",
      "10 clips per 30-second scene, 3 seconds each",
      "14-day trial",
    ],
  },
  {
    key: "pro",
    name: "Pro",
    priceMonthly: "$79",
    priceYearly: "$790",
    credits: 600,
    featured: true,
    features: ["600 credits a month", "4K assets", "Priority stock", "14-day trial"],
  },
  {
    key: "advanced",
    name: "Advanced",
    priceMonthly: "$299",
    priceYearly: "$2990",
    credits: 2000,
    featured: false,
    features: ["2,000 credits a month", "White-label", "Team seats", "14-day trial"],
  },
];

export { RENDER_CREDIT_COST };

export const SUPPORT_EMAIL = "tdogga14@gmail.com";

export const CREDIT_LINE = `A render costs ${RENDER_CREDIT_COST} credits at any length.`;

export const FAQS = [
  [
    "What does FacelessForge make?",
    "You bring a topic. It writes the script, records the voiceover, adds footage and captions, and can upload the finished video to your YouTube channel on a schedule you set.",
  ],
  [
    "How does YouTube access work?",
    "FacelessForge asks for one permission: to upload videos to your channel. It uses that permission only to upload videos you generated, when you press upload or on a schedule you turn on. It does not read your watch history, your subscriptions, or any other part of your Google account. You can disconnect in the app, and you can remove access at myaccount.google.com/permissions. Use of Google API data follows the Google API Services User Data Policy, including Limited Use.",
  ],
  [
    "What is a credit?",
    `${CREDIT_LINE} Basic includes 150 credits a month, Pro 600, and Advanced 2,000.`,
  ],
  [
    "Can I get a refund?",
    "You can ask for a refund of unused credits within 14 days of purchase. Used credits are not refundable. Nothing in the terms limits your rights under the Australian Consumer Law.",
  ],
  [
    "Who is responsible for YouTube's rules?",
    "You review content before it is published, and you are responsible for what you publish. You must follow the YouTube Terms of Service. FacelessForge is not liable for demonetisation, copyright strikes, or lost revenue.",
  ],
  [
    "Where does the footage come from?",
    "Stock footage is searched on Pexels, with Pixabay and Unsplash as fallbacks. You are responsible for checking the licence before you publish. Attribution is shown in the app and is not burned into the video file.",
  ],
  [
    "How do I contact you?",
    `Email ${SUPPORT_EMAIL}. To delete your account and data, use that address. The privacy policy says those requests are acted on within 30 days.`,
  ],
];

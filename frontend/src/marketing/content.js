export const PAGE_TITLE =
  "FacelessForge — Post a faceless video every day, without a camera";

export const PAGE_DESCRIPTION =
  "Automated faceless YouTube channel: script, AI voiceover, stock footage, captions, and a finished video ready to upload — no filming required.";

export const HERO_TITLE = "Post a faceless video every day. Never pick up a camera.";

export const HERO_BODY =
  "You bring the topic. FacelessForge writes the script, records the voice, finds the footage, burns in captions, and hands you a finished video, ready to upload.";

export const HERO_CAPTION = "One topic in. A finished video out.";

export const STAGES = [
  ["Script", "A hook and a full script, written from the topic you type."],
  ["Voice", "A natural voiceover, recorded for you."],
  ["Footage", "Licensed clips matched to every scene."],
  ["Captions", "Subtitles on the picture, with the sound checked."],
  ["Upload", "A finished video, ready for you to upload."],
];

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
      "7-day trial",
    ],
  },
  {
    key: "pro",
    name: "Pro",
    priceMonthly: "$85",
    priceYearly: "$850",
    credits: 600,
    featured: true,
    features: ["600 credits a month", "4K assets", "Priority stock", "7-day trial"],
  },
  {
    key: "advanced",
    name: "Advanced",
    priceMonthly: "$299",
    priceYearly: "$2990",
    credits: 2000,
    featured: false,
    features: ["2,000 credits a month", "White-label", "Team seats", "7-day trial"],
  },
];

export const SUPPORT_EMAIL = "support@ethinx.solutions";

export const CREDIT_LINE = `Renders cost 6 credits up to 90 seconds, 7 up to 3 minutes, 23 up to 30 minutes, and 46 up to an hour.`;

export const FAQS = [
  [
    "What does FacelessForge make?",
    "You bring a topic. It writes the script, records the voiceover, adds footage and captions, and gives you a finished video to upload to your YouTube channel.",
  ],
  [
    "How does YouTube access work?",
    "FacelessForge asks for one permission: to upload videos to your channel. It uses that permission only to upload videos you generated, when you press upload. It does not read your watch history, your subscriptions, or any other part of your Google account. You can disconnect in the app, and you can remove access at myaccount.google.com/permissions. Use of Google API data follows the Google API Services User Data Policy, including Limited Use.",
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

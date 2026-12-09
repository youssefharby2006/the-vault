import {
  ClipboardList,
  FilePlus2,
  Globe,
  MessagesSquare,
  Quote,
  ScanSearch,
  Search,
  SearchX,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";

import { VaultMark } from "@/assets/brand/VaultMark";
import { PageContainer } from "@/components/layout";
import { Separator } from "@/components/ui/separator";
import { useDocumentTitle } from "@/hooks";
import { cn } from "@/lib/utils";

/**
 * The Vault | About
 * -----------------------------------------------------------------------------
 * The one page in the product that is allowed to be expressive. Everything else
 * is a working surface where decoration would be noise; this is where somebody
 * lands to find out what they are looking at, so it can afford a hero.
 *
 * Three sections, each with room around it: what The Vault is, what a person
 * can do with it, and why its answers can be trusted. Every claim here is
 * something the product does today; a feature that is planned belongs in the
 * roadmap, not on this page.
 */

interface Item {
  readonly icon: LucideIcon;
  readonly title: string;
  readonly description: string;
}

/**
 * Where a capability has a command or a place in the product, the card names
 * it, so the page doubles as the list of what to type.
 */
const CAPABILITIES: readonly Item[] = [
  {
    icon: MessagesSquare,
    title: "Ask in plain English",
    description:
      "Questions are answered from HubSpot documentation, with numbered citations you can open.",
  },
  {
    icon: Globe,
    title: "Web search when needed",
    description:
      "When the knowledge base falls short, The Vault searches the public web and labels those answers as external.",
  },
  {
    icon: ClipboardList,
    title: "Your ClickUp work",
    description:
      "/clickup, /comments and /attachment answer from task descriptions, comment threads and linked files.",
  },
  {
    icon: ScanSearch,
    title: "Document review",
    description:
      "/review-document checks documents against each other and against what The Vault knows.",
  },
  {
    icon: FilePlus2,
    title: "Proposal builder",
    description:
      "/build-proposal turns a client brief into a proposal, section by section, ready to export to Word.",
  },
  {
    icon: Search,
    title: "Saved and searchable",
    description:
      "Every chat and proposal is kept. Find one with Ctrl K, and delete the ones you no longer need.",
  },
];

const PRINCIPLES: readonly Item[] = [
  {
    icon: Quote,
    title: "Cited",
    description:
      "Every answer shows the sources it was written from, so you can check it before you repeat it.",
  },
  {
    icon: SearchX,
    title: "Honest",
    description:
      "When nothing reliable is found, The Vault says so rather than guessing.",
  },
  {
    icon: ShieldCheck,
    title: "Careful with clients",
    description:
      "Client names and identifiers are replaced with placeholders before ClickUp material, reviews and proposals reach the AI model.",
  },
];

export function AboutPage() {
  useDocumentTitle("About The Vault");

  return (
    <PageContainer>
      <div className="flex flex-col gap-14 pb-20">
        <BrandHero />

        <section className="flex flex-col gap-5">
          <SectionHeading
            title="What you can do"
            lead="Type a question, or start with / to pick a command."
          />
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {CAPABILITIES.map((item) => (
              <CapabilityCard key={item.title} {...item} />
            ))}
          </div>
        </section>

        <section className="flex flex-col gap-5">
          <SectionHeading
            title="Answers you can trust on a client call"
            lead="The single test The Vault is built for."
          />
          <div className="grid gap-8 sm:grid-cols-3">
            {PRINCIPLES.map((item) => (
              <Principle key={item.title} {...item} />
            ))}
          </div>
        </section>
      </div>
    </PageContainer>
  );
}

function SectionHeading({ title, lead }: { title: string; lead: string }) {
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-1">
        <h2 className="text-h3 text-primary">{title}</h2>
        <p className="text-sm text-tertiary">{lead}</p>
      </div>
      <Separator />
    </div>
  );
}

/* ------------------------------------------------------------ CAPABILITIES */

function CapabilityCard({ icon: Icon, title, description }: Item) {
  return (
    <div
      className={cn(
        "flex flex-col gap-4 rounded-xl border border-border",
        "bg-surface-raised p-6",
        "transition-[border-color,background-color] duration-[180ms] ease-standard",
        "hover:border-border-strong hover:bg-surface-overlay",
      )}
    >
      <IconTile icon={Icon} />

      <div className="flex flex-col gap-1.5">
        <h3 className="text-primary text-base font-semibold">{title}</h3>
        <p className="text-secondary text-sm leading-relaxed">{description}</p>
      </div>
    </div>
  );
}

/** Lighter than a card on purpose, so the two sections do not read as one
 *  long grid of boxes. */
function Principle({ icon: Icon, title, description }: Item) {
  return (
    <div className="flex flex-col gap-3">
      <IconTile icon={Icon} />
      <div className="flex flex-col gap-1.5">
        <h3 className="text-primary text-base font-semibold">{title}</h3>
        <p className="text-secondary text-sm leading-relaxed">{description}</p>
      </div>
    </div>
  );
}

function IconTile({ icon: Icon }: { icon: LucideIcon }) {
  return (
    <span
      aria-hidden
      className={cn(
        "grid size-10 shrink-0 place-items-center rounded-lg",
        "border border-accent-border bg-accent-subtle text-accent-text",
      )}
    >
      <Icon className="size-[18px]" />
    </span>
  );
}

/* ------------------------------------------------------------------- HERO */

function BrandHero() {
  return (
    <section
      className={cn(
        "relative overflow-hidden rounded-2xl border border-border",
        "bg-surface-raised",
      )}
    >
      {/* Ambient depth. Two layers, both already in the design system: a radial
          accent wash, and the grid faded out toward the edges with a mask so it
          reads as texture rather than as a table. */}
      <div aria-hidden className="wash-accent absolute inset-0" />
      <div
        aria-hidden
        className={cn(
          "wash-grid absolute inset-0 opacity-70",
          "[mask-image:radial-gradient(ellipse_at_center,black_0%,transparent_72%)]",
        )}
      />

      <div className="relative flex flex-col items-center px-6 py-16 text-center sm:py-20">
        <HeroMark />

        <span className="eyebrow animate-fade-in mt-8">About The Vault</span>

        <h1 className="text-primary animate-rise mt-3 max-w-xl text-display">
          Meticulosity&apos;s knowledge, one question away.
        </h1>

        <p className="text-secondary animate-rise mt-5 max-w-reading text-lg">
          The Vault answers from HubSpot documentation and your team&apos;s
          ClickUp work, reviews documents and drafts proposals. Every answer
          shows where it came from, and when the answer is not there, it says
          so.
        </p>
      </div>
    </section>
  );
}

/**
 * The mark in its plate, with three rings breathing around it on a stagger.
 * Sizes step down toward the plate and opacity steps up, so the eye is pulled
 * inward to the mark rather than out to the decoration.
 *
 * Centred with inset-0 and auto margins rather than the grid's place-items:
 * aligning an absolutely positioned child through grid alignment is spec-legal
 * but unevenly implemented, and decoration that drifts off-centre in one
 * browser is worse than no decoration. Reduced motion is handled globally.
 */
function HeroMark() {
  const rings = [
    { size: "size-40", opacity: "opacity-20", delay: 0 },
    { size: "size-32", opacity: "opacity-35", delay: 500 },
    { size: "size-24", opacity: "opacity-55", delay: 1000 },
  ];

  return (
    <div className="relative grid size-40 shrink-0 place-items-center">
      {rings.map((ring) => (
        <span
          key={ring.size}
          aria-hidden
          style={{ animationDelay: `${String(ring.delay)}ms` }}
          className={cn(
            "animate-pulse-soft absolute inset-0 m-auto rounded-full",
            "border border-accent-border",
            ring.size,
            ring.opacity,
          )}
        />
      ))}

      <span
        className={cn(
          "relative grid size-16 place-items-center rounded-2xl",
          "bg-accent text-on-accent shadow-glow",
        )}
      >
        <VaultMark size={40} />
      </span>
    </div>
  );
}

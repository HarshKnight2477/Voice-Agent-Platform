import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { Field, Input } from "@/components/ui/field";
import type { AgentConfig } from "@/features/agents/api";
import { BusinessSection, HandoffSection, RulesSection } from "@/features/agents/sections";
import { WorkflowsSection } from "@/features/agents/workflows-section";

const base = {
  schema_version: 1,
  purpose: "Answer calls.",
  language: "en-US",
  greeting: "Hi",
  outbound_greeting: "",
  personality: { tone: "friendly", verbosity: "brief", persona_name: "" },
  business: { name: "Sunrise Cafe", timezone: "Asia/Kolkata", hours: {}, address: "", website: "" },
  voice: { provider: "local", voice_id: "af_heart", speaking_rate: 1 },
  business_rules: [],
  escalation: { enabled: true, transfer_number: "", triggers: ["caller_requests_human"], after_hours_message: "" },
  safety: { ai_disclosure: "AI", recording_notice: "", forbidden_topics: [] },
  limits: { max_call_seconds: 900, max_tool_iterations_per_turn: 4, max_silence_reprompts: 2 },
  tools: [],
  knowledge_base_ids: [],
  workflows: [],
  advanced: {
    extra_instructions: "",
    llm: { provider: "anthropic", model: "balanced", effort: "low", max_output_tokens: 400 },
    interruptions_enabled: true,
    min_interruption_words: 2,
    endpointing_min_delay_ms: 400,
    endpointing_max_delay_ms: 3000,
  },
} as unknown as AgentConfig;

function Harness({ Section, onConfig }: { Section: typeof BusinessSection; onConfig: (c: AgentConfig) => void }) {
  const [config, setConfig] = useState(base);
  return (
    <QueryClientProvider client={new QueryClient()}>
      <Section
        config={config}
        advanced={false}
        update={(change) =>
          setConfig((c) => {
            const next = change(c);
            onConfig(next);
            return next;
          })
        }
      />
    </QueryClientProvider>
  );
}

describe("Field", () => {
  it("labels its control and announces errors", () => {
    render(<Field label="Email" error="Enter a valid email">{(p) => <Input {...p} />}</Field>);
    const input = screen.getByLabelText("Email");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAccessibleDescription("Enter a valid email");
  });
});

describe("BusinessSection", () => {
  it("opening a day adds default hours", () => {
    let latest = base;
    render(<Harness Section={BusinessSection} onConfig={(c) => (latest = c)} />);
    fireEvent.click(screen.getByLabelText("Monday"));
    expect(latest.business.hours.mon).toEqual([{ open: "09:00", close: "18:00" }]);
    expect(screen.getByLabelText("Monday opens")).toHaveValue("09:00");
  });
});

describe("RulesSection", () => {
  it("adds a rule with Enter and removes it", () => {
    let latest = base;
    render(<Harness Section={RulesSection} onConfig={(c) => (latest = c)} />);
    const input = screen.getByLabelText("New rule");
    fireEvent.change(input, { target: { value: "Groups over 10 need a callback." } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(latest.business_rules).toEqual(["Groups over 10 need a callback."]);
    fireEvent.click(screen.getByLabelText("Remove rule"));
    expect(latest.business_rules).toEqual([]);
  });
});

describe("HandoffSection", () => {
  it("strips spaces from the transfer number and toggles triggers", () => {
    let latest = base;
    render(<Harness Section={HandoffSection} onConfig={(c) => (latest = c)} />);
    fireEvent.change(screen.getByLabelText("Transfer calls to"), { target: { value: "+91 98000 00001" } });
    expect(latest.escalation.transfer_number).toBe("+919800000001");
    fireEvent.click(screen.getByLabelText("The caller is clearly upset"));
    expect(latest.escalation.triggers).toContain("high_frustration");
  });
});

describe("WorkflowsSection", () => {
  it("adds the callback flow and protects steps the action needs", () => {
    let latest = base;
    render(<Harness Section={WorkflowsSection} onConfig={(c) => (latest = c)} />);
    fireEvent.click(screen.getByRole("button", { name: /Callback request/ }));
    expect(latest.workflows[0].key).toBe("callback");
    expect(latest.workflows[0].action?.tool).toBe("take_message");
    for (const remove of screen.getAllByLabelText("Remove question")) expect(remove).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: /Add a question/ }));
    expect(latest.workflows[0].steps).toHaveLength(4);
  });
});

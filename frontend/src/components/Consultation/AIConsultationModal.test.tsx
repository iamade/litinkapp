/**
 * @vitest-environment jsdom
 *
 * KAN-147: AIConsultationModal must forward trailer intent (outputType +
 * trailerConfig) in the onComplete payload for trailer content types and
 * leave non-trailer payloads unchanged.
 */
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import * as matchers from "@testing-library/jest-dom/matchers";

expect.extend(matchers);

const mocks = vi.hoisted(() => ({
  upload: vi.fn(),
  post: vi.fn(),
}));

vi.mock("../../lib/api", () => ({
  apiClient: { upload: mocks.upload, post: mocks.post },
}));

vi.mock("../../contexts/AuthContext", () => ({
  useAuth: () => ({ user: { subscription_tier: "free" } }),
}));

import { AIConsultationModal } from "./AIConsultationModal";

const makeFile = () =>
  new File(["story text"], "story.txt", { type: "text/plain" });

const chatResponse = (contentType: string) => ({
  ai_message: "Ready to create your project!",
  ready_to_proceed: true,
  project_config: {
    project_type: "entertainment",
    content_type: contentType,
    terminology: "Film",
    universe_name: "Test Universe",
  },
  messages_used: 2,
  messages_remaining: 13,
  message_limit: 15,
});

const createViaConsultation = async (
  contentType: string,
  onComplete: ReturnType<typeof vi.fn>
) => {
  mocks.post.mockResolvedValue(chatResponse(contentType));

  render(
    <AIConsultationModal
      files={[makeFile()]}
      initialPrompt="make a trailer"
      onComplete={onComplete}
      onCancel={vi.fn()}
    />
  );

  const input = await screen.findByPlaceholderText(
    "Type a message or select an option above..."
  );
  await waitFor(() => expect(input).not.toBeDisabled());
  await userEvent.type(input, "make it a trailer{enter}");

  const createButton = await screen.findByRole("button", {
    name: /create project/i,
  });
  await waitFor(() => expect(createButton).toBeEnabled());
  await userEvent.click(createButton);
};

describe("AIConsultationModal trailer intent (KAN-147)", () => {
  beforeAll(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });

  beforeEach(() => {
    mocks.upload.mockResolvedValue({
      status: "completed",
      content_analysis: {
        document_type: "story",
        title: "Test Universe",
        summary: "A test story.",
        quality_assessment: "good",
      },
      file_summary: "story file",
    });
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("trailer contentType forwards outputType=trailer + default trailerConfig in onComplete", async () => {
    const onComplete = vi.fn();
    await createViaConsultation("trailer_promo", onComplete);

    expect(onComplete).toHaveBeenCalledTimes(1);
    const payload = onComplete.mock.calls[0][0];
    expect(payload.contentType).toBe("trailer_promo");
    expect(payload.outputType).toBe("trailer");
    expect(payload.trailerConfig).toEqual({
      target_duration_seconds: 90,
      tone: "epic",
      style: "cinematic",
    });
  });

  it("non-trailer contentType payload omits outputType and trailerConfig", async () => {
    const onComplete = vi.fn();
    await createViaConsultation("single_script", onComplete);

    expect(onComplete).toHaveBeenCalledTimes(1);
    const payload = onComplete.mock.calls[0][0];
    expect(payload.contentType).toBe("single_script");
    expect(payload).not.toHaveProperty("outputType");
    expect(payload).not.toHaveProperty("trailerConfig");
  });
});

describe("AIConsultationModal keeps the trailer choice (KAN-543)", () => {
  beforeAll(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
  });

  const option = (id: string, label: string, recommended = false) => ({
    id,
    label,
    description: `${id} option`,
    recommended,
    disabled: false,
  });

  const setup = async (recommended = "trailer_promo") => {
    mocks.upload.mockResolvedValue({
      status: "completed",
      content_analysis: { title: "Test Universe" },
      recommended_action: recommended,
      suggested_actions: [
        option("trailer_promo", "Trailer / Promo", recommended === "trailer_promo"),
        option("marketing_ad", "Marketing Ad"),
        option("storyboard", "Storyboard"),
        option("script_expansion", "Expand into Script"),
      ],
    });
    const onComplete = vi.fn();
    const onSkip = vi.fn();
    render(
      <AIConsultationModal
        files={[makeFile()]}
        initialPrompt=""
        onComplete={onComplete}
        onSkip={onSkip}
        onCancel={vi.fn()}
      />
    );
    await screen.findByText("trailer_promo option");
    return { onComplete, onSkip };
  };

  const click = async (name: RegExp) =>
    userEvent.click(await screen.findByRole("button", { name }));

  const reply = (contentType?: string, projectType = "entertainment") => ({
    ai_message: "Ready!",
    ready_to_proceed: true,
    project_config: { project_type: projectType, content_type: contentType },
  });

  const expectTrailer = (onComplete: ReturnType<typeof vi.fn>) => {
    expect(onComplete).toHaveBeenCalledTimes(1);
    const payload = onComplete.mock.calls[0][0];
    expect(payload).toMatchObject({
      projectType: "entertainment",
      contentType: "trailer_promo",
      terminology: "Film",
      universeName: "Test Universe",
      outputType: "trailer",
      trailerConfig: { target_duration_seconds: 90, tone: "epic", style: "cinematic" },
    });
    expect(payload.consultationData.agreements.content_type).toBe("trailer_promo");
  };

  it("recommended trailer confirmed without clicking sends a trailer", async () => {
    const { onComplete } = await setup();
    await click(/confirm & create/i);
    expectTrailer(onComplete);
  });

  it("recommended trailer survives a typed reply with no content type", async () => {
    const { onComplete } = await setup();
    mocks.post.mockResolvedValue(reply());
    await userEvent.type(
      screen.getByPlaceholderText("Type a message or select an option above..."),
      "go ahead{enter}"
    );
    await click(/create project/i);
    expectTrailer(onComplete);
  });

  it.each([
    ["an 'ad' AI reply", reply("ad", "marketing")],
    ["no content type", reply()],
    ["a reply that is not ready", { ai_message: "Tell me more" }],
  ])("clicked trailer wins over %s", async (_name, response) => {
    const { onComplete } = await setup("script_expansion");
    mocks.post.mockResolvedValue(response);
    await click(/trailer_promo option/i);
    await screen.findByText(response.ai_message);
    await click(/create project|confirm & create/i);
    expectTrailer(onComplete);
  });

  it("clicked trailer then Skip & Create stays a trailer", async () => {
    const { onComplete, onSkip } = await setup("script_expansion");
    mocks.post.mockResolvedValue(reply("ad", "marketing"));
    await click(/trailer_promo option/i);
    await screen.findByText("Ready!");
    await userEvent.click(screen.getAllByRole("button", { name: /skip & create/i })[0]);
    expectTrailer(onComplete);
    expect(onSkip).not.toHaveBeenCalled();
  });

  it("Skip & Create without a clicked trailer still uses onSkip", async () => {
    const { onComplete, onSkip } = await setup();
    await userEvent.click(screen.getAllByRole("button", { name: /skip & create/i })[0]);
    expect(onSkip).toHaveBeenCalledTimes(1);
    expect(onComplete).not.toHaveBeenCalled();
  });

  it.each([
    ["marketing_ad option", "ad", "marketing"],
    ["storyboard option", "storyboard", "entertainment"],
    ["script_expansion option", "single_script", "entertainment"],
  ])("clicking %s over a recommended trailer is not a trailer", async (name, contentType, projectType) => {
    const { onComplete } = await setup();
    mocks.post.mockResolvedValue(reply(contentType, projectType));
    await click(new RegExp(name, "i"));
    await click(/create project/i);
    const payload = onComplete.mock.calls[0][0];
    expect(payload).toMatchObject({ contentType, projectType });
    expect(payload).not.toHaveProperty("outputType");
    expect(payload).not.toHaveProperty("trailerConfig");
  });

  it("clicked storyboard with no content type in the reply is not a trailer", async () => {
    const { onComplete } = await setup();
    mocks.post.mockResolvedValue(reply());
    await click(/storyboard option/i);
    await click(/create project/i);
    expect(onComplete.mock.calls[0][0].contentType).toBe("single_script");
    expect(onComplete.mock.calls[0][0]).not.toHaveProperty("outputType");
  });
});

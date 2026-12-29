import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

// KAN-540: finished-video "Create final video" + server-route download.
// fetch is mocked at the service boundary (apiClient -> global fetch) so the
// component can be rendered whole without touching the network.

vi.mock('../../../contexts/ScriptSelectionContext', async () => {
  const actual = await vi.importActual<Record<string, unknown>>(
    '../../../contexts/ScriptSelectionContext'
  );
  return {
    ...actual,
    useScriptSelection: () => ({
      selectedScriptId: 'script-1',
      selectedChapterId: 'chapter-1',
      selectedSegmentId: null,
      isSwitching: false,
      selectScript: vi.fn(),
      clearScript: vi.fn(),
    }),
  };
});

// A minimal storyboard context so the panel is not in its setup gate
// (showSetupGate would otherwise return the "No scenes available" view).
const usableAudio = {
  id: 'audio-1',
  url: 'https://storage.example.test/a1.mp3',
  status: 'completed',
  duration: 6,
  sceneNumber: 1,
  shotIndex: 0,
};

const storyboardContextStub = {
  sceneImagesMap: {
    1: [{ id: 'img-1', url: 'https://storage.example.test/img1.png', shotType: 'key_scene', shotIndex: 0 }],
  },
  excludedImageIds: new Set<string>(),
  selectedSceneImages: { 1: 'https://storage.example.test/img1.png' },
  imageOrderByScene: { 1: ['img-1'] },
  selectedAudioIds: new Set<string>(['audio-1']),
  scenes: [{ scene_number: 1 }],
  getAudioForShot: () => [usableAudio],
};

vi.mock('../../../contexts/StoryboardContext', () => ({
  useStoryboardOptional: () => storyboardContextStub,
}));

vi.mock('../../../hooks/useCreditBalance', () => ({
  useCreditBalance: () => ({ balance: 500, loading: false, refreshBalance: vi.fn() }),
}));

vi.mock('../../../services/subscriptionService', () => {
  const watermarkStatus = {
    tier: 'free',
    has_watermark: true,
    can_remove_watermark: false,
  };
  const downloadStatus = {
    tier: 'free',
    can_download: true,
    downloads_used_today: 0,
    daily_download_limit: 1,
    downloads_remaining_today: 1,
    allowed_qualities: ['medium'],
    upgrade_tier: 'basic',
  };
  return {
    subscriptionService: {
      getWatermarkStatus: vi.fn().mockResolvedValue(watermarkStatus),
      getDownloadStatus: vi.fn().mockResolvedValue(downloadStatus),
    },
  };
});

// The real hook only initializes scenes after several timed re-renders; this
// test targets the create/download flow, so provide one ready scene and the
// real server-route download behaviour.
vi.mock('../../../hooks/useVideoProduction', async () => {
  const { downloadFinalVideo } = await vi.importActual<
    typeof import('../../../lib/finalVideoDownload')
  >('../../../lib/finalVideoDownload');

  const editorSettings = {
    resolution: '1080p',
    fps: 30,
    aspectRatio: '16:9',
    outputFormat: 'mp4',
    quality: 'high',
  };

  return {
    useVideoProduction: ({ videoGenerationId }: { videoGenerationId?: string | null }) => ({
      videoProduction: null,
      scenes: [
        {
          id: 'scene-1',
          sceneNumber: 1,
          shotType: 'key_scene',
          shotIndex: 0,
          imageUrl: 'https://storage.example.test/img1.png',
          audioFiles: ['https://storage.example.test/a1.mp3'],
          duration: 5,
          transitions: [{ type: 'none', duration: 0.5 }],
          status: 'completed',
        },
      ],
      editorSettings,
      isLoading: false,
      isRendering: false,
      renderingProgress: 0,
      initializeScenes: vi.fn(),
      updateScene: vi.fn(),
      reorderScenes: vi.fn(),
      addTransition: vi.fn(),
      updateEditorSettings: vi.fn(),
      renderWithOpenShot: vi.fn(),
      processWithFFmpeg: vi.fn(),
      saveProduction: vi.fn(),
      startPipeline: vi.fn(),
      renderVideo: vi.fn(),
      refetch: vi.fn(),
      downloadVideo: async (quality?: string, options?: { removeWatermark?: boolean }) =>
        downloadFinalVideo({
          videoGenerationId,
          removeWatermark: options?.removeWatermark === true,
          filename: `video-chapter-1-${quality || 'high'}.mp4`,
        }),
    }),
  };
});

vi.mock('../SceneTimeline', () => ({
  default: () => <div data-testid="scene-timeline" />,
}));

vi.mock('../VideoPreview', () => ({
  default: () => <div data-testid="video-preview" />,
}));

vi.mock('../EditorSettingsPanel', () => ({
  default: () => <div data-testid="editor-settings" />,
}));

vi.mock('../RenderingProgress', () => ({
  default: () => <div data-testid="rendering-progress" />,
}));

vi.mock('../../Credits/InsufficientCreditsModal', () => ({
  default: () => null,
}));

import VideoProductionPanel from '../VideoProductionPanel';

const GENERATION_ID = '550e8400-e29b-41d4-a716-446655440000';
const MERGE_ID = '6ba7b810-9dad-11d1-80b4-00c04fd430c8';
const RAW_STORAGE_URL = 'https://storage.example.test/users/u/merge/final.mp4';

const generation = {
  id: GENERATION_ID,
  script_id: 'script-1',
  generation_status: 'completed',
  video_url: RAW_STORAGE_URL,
  video_data: {
    scene_videos: [
      { scene_id: 'scene_1', scene_number: 1, video_url: 'https://storage.example.test/s1.mp4' },
    ],
  },
};

const baseProps = {
  chapterId: 'chapter-1',
  chapterTitle: 'Chapter One',
  imageUrls: ['https://storage.example.test/img1.png'],
  audioFiles: ['https://storage.example.test/a1.mp3'],
  onGenerateVideo: vi.fn(),
  videoStatus: 'completed',
  canGenerateVideo: true,
  selectedScript: {
    id: 'script-1',
    chapter_id: 'chapter-1',
    script_style: 'cinematic',
    script_name: 'S1',
    script: '',
    scene_descriptions: [],
    characters: [],
    character_details: '',
    acts: [],
    beats: [],
    scenes: [],
    created_at: '2026-01-01',
    status: 'ready' as const,
  },
  videoGenerations: [generation],
  generatingShotIds: new Set<string>(),
};

type MergeStatusPayload = Record<string, unknown>;

const mergeNotStarted: MergeStatusPayload = {
  video_generation_id: GENERATION_ID,
  merge_status: 'video_generated',
  is_merging: false,
  is_completed: false,
  final_video_url: null,
  error_message: null,
  merge_operation_id: null,
  lipsync_warnings: [],
  merge_statistics: {},
};

const mergePending: MergeStatusPayload = {
  video_generation_id: GENERATION_ID,
  merge_status: 'merging_audio',
  is_merging: true,
  is_completed: false,
  final_video_url: null,
  error_message: null,
  merge_operation_id: null,
  lipsync_warnings: [],
  merge_statistics: { total_scenes_merged: 1 },
};

const mergeCompleted: MergeStatusPayload = {
  video_generation_id: GENERATION_ID,
  merge_status: 'completed',
  is_merging: false,
  is_completed: true,
  final_video_url: RAW_STORAGE_URL,
  error_message: null,
  merge_operation_id: MERGE_ID,
  lipsync_warnings: [],
  merge_statistics: { total_scenes_merged: 1 },
};

function jsonResponse(payload: unknown, ok = true, status = 200) {
  return Promise.resolve({
    ok,
    status,
    headers: new Headers({ 'content-type': 'application/json' }),
    json: () => Promise.resolve(payload),
    text: () => Promise.resolve(JSON.stringify(payload)),
  } as unknown as Response);
}

let chapterFinalVideoPayload: MergeStatusPayload = { has_generation: false };
let statusBeforeStart: MergeStatusPayload;
let statusAfterStart: MergeStatusPayload[];
let mergeStarted = false;

const fetchMock = vi.fn((input: RequestInfo | URL) => {
  const url = typeof input === 'string' ? input : input.toString();

  if (url.includes('/subscriptions/watermark-status') || url.includes('/subscriptions/download-status')) {
    return jsonResponse({});
  }
  if (url.includes('/ai/chapter-final-video/')) {
    return jsonResponse(chapterFinalVideoPayload);
  }
  if (url.includes('/ai/merge-status/')) {
    if (!mergeStarted) return jsonResponse(statusBeforeStart);
    const next = statusAfterStart.length > 1 ? statusAfterStart.shift()! : statusAfterStart[0];
    return jsonResponse(next);
  }
  if (url.includes('/ai/retry-generation/')) {
    mergeStarted = true;
    return jsonResponse({
      message: 'Retrying from step: audio_video_merge',
      video_generation_id: GENERATION_ID,
      retry_step: 'audio_video_merge',
      task_id: 'task-1',
      new_status: 'merging_audio',
    });
  }
  if (url.includes(`/merge/${MERGE_ID}/download`)) {
    return Promise.resolve({
      ok: true,
      status: 200,
      headers: new Headers({ 'content-type': 'video/mp4' }),
      blob: () => Promise.resolve(new Blob(['fake-mp4'], { type: 'video/mp4' })),
      json: () => Promise.resolve({}),
    } as unknown as Response);
  }
  return jsonResponse({});
});

function renderPanel() {
  return render(<VideoProductionPanel {...(baseProps as unknown as React.ComponentProps<typeof VideoProductionPanel>)} />);
}

describe('KAN-540 create final video', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock);
    chapterFinalVideoPayload = { has_generation: false };
    statusBeforeStart = { ...mergeNotStarted };
    statusAfterStart = [{ ...mergePending }];
    mergeStarted = false;
    fetchMock.mockClear();
    URL.createObjectURL = vi.fn(() => 'blob:mock-download');
    // jsdom keeps anchor click navigation in place; stub it.
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('(a) tells the user that music and effects are missing before creation', async () => {
    renderPanel();

    expect(
      await screen.findByText(/Music and sound effects are not included yet/i)
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Create final video/i })).toBeInTheDocument();
    // Nothing has been created yet.
    expect(screen.queryByText('Rendered Video')).not.toBeInTheDocument();
  });

  it('(b) calls the merge endpoint, polls merge-status, then shows the rendered video with Download', async () => {
    statusBeforeStart = { ...mergeNotStarted };
    statusAfterStart = [{ ...mergePending }, { ...mergeCompleted }];

    renderPanel();
    fireEvent.click(await screen.findByRole('button', { name: /Create final video/i }));

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([input]) =>
          String(input).includes(`/ai/retry-generation/${GENERATION_ID}`)
        )
      ).toBe(true);
    }, { timeout: 4000 });

    await waitFor(() => {
      expect(screen.getByText('Rendered Video')).toBeInTheDocument();
    }, { timeout: 12000 });

    const mergeCalls = fetchMock.mock.calls.filter(([input]) =>
      String(input).includes(`/ai/merge-status/${GENERATION_ID}`)
    );
    expect(mergeCalls.length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole('button', { name: /Download/i })).toBeInTheDocument();
  }, 20000);

  it('(c) shows the server failure message with affected scenes and no Download control', async () => {
    statusBeforeStart = {
        video_generation_id: GENERATION_ID,
        merge_status: 'failed',
        is_merging: false,
        is_completed: false,
        final_video_url: null,
        error_message:
          'Missing scripted speech, merge aborted: scene_2 (2/3 lines missing); scene_4 (no clip)',
        merge_operation_id: null,
        lipsync_warnings: [],
    };

    renderPanel();

    expect(await screen.findByText(/scene_2 \(2\/3 lines missing\)/)).toBeInTheDocument();
    expect(screen.getByText(/scene_4 \(no clip\)/)).toBeInTheDocument();
    expect(screen.queryByText('Rendered Video')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Download$/i })).not.toBeInTheDocument();
  });

  it('(d) shows the video and names the scenes when only lip-sync warnings exist', async () => {
    statusBeforeStart = { ...mergeCompleted, lipsync_warnings: ['scene_2', 'scene_5'] };

    renderPanel();

    expect(await screen.findByText('Rendered Video')).toBeInTheDocument();
    expect(screen.getByText(/scene_2, scene_5/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Download/i })).toBeInTheDocument();
  });

  it('(e) downloading hits the server /download route and never the raw storage URL', async () => {
    statusBeforeStart = { ...mergeCompleted };

    renderPanel();
    expect(await screen.findByText('Rendered Video')).toBeInTheDocument();

    // Open the quality menu and pick the allowed quality.
    const downloadButton = screen.getByRole('button', { name: /^Download$/i });
    fireEvent.mouseOver(downloadButton.parentElement as HTMLElement);
    fireEvent.click(await screen.findByRole('button', { name: /Medium Quality/i }));

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([input]) => String(input).includes(`/merge/${MERGE_ID}/download`))
      ).toBe(true);
    });

    const downloadCall = fetchMock.mock.calls.find(([input]) =>
      String(input).includes('/download')
    );
    const downloadUrl = String(downloadCall![0]);
    expect(downloadUrl).toContain(`/merge/${MERGE_ID}/download`);
    expect(downloadUrl).toContain('remove_watermark=false');
    // The raw storage URL is only used for the preview <video>, never fetched for download.
    expect(
      fetchMock.mock.calls.some(([input]) => String(input) === RAW_STORAGE_URL)
    ).toBe(false);
  }, 15000);

  it('(f) a Free tier user never requests remove_watermark=true', async () => {
    statusBeforeStart = { ...mergeCompleted };

    renderPanel();
    expect(await screen.findByText('Rendered Video')).toBeInTheDocument();

    // Free tier: the clean-download option must not be offered at all.
    expect(screen.queryByText(/Download without watermark/i)).not.toBeInTheDocument();

    const downloadButton = screen.getByRole('button', { name: /^Download$/i });
    fireEvent.mouseOver(downloadButton.parentElement as HTMLElement);
    fireEvent.click(await screen.findByRole('button', { name: /Medium Quality/i }));

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([input]) => String(input).includes('/download'))
      ).toBe(true);
    });

    const downloadUrls = fetchMock.mock.calls
      .map(([input]) => String(input))
      .filter(url => url.includes('/download'));
    expect(downloadUrls.length).toBeGreaterThan(0);
    downloadUrls.forEach(url => {
      expect(url).toContain('remove_watermark=false');
      expect(url).not.toContain('remove_watermark=true');
    });
  }, 15000);

  it('(g) finds the finished video through the chapter summary when no generation id is passed', async () => {
    // The panel used to depend entirely on a generation id prop; with none, the
    // Rendered Video block could never render. The chapter endpoint supplies it.
    chapterFinalVideoPayload = {
      chapter_id: 'chapter-1',
      script_id: 'script-1',
      video_generation_id: GENERATION_ID,
      has_generation: true,
      merge_status: 'completed',
      merge_operation_status: 'COMPLETED',
      can_create: true,
      is_merging: false,
      is_completed: true,
      final_video_url: RAW_STORAGE_URL,
      merge_operation_id: MERGE_ID,
      error_message: null,
      lipsync_warnings: [],
      merge_statistics: { total_scenes_merged: 1 },
    };

    const noGenerationProps = { ...baseProps, videoGenerations: [] };
    render(
      <VideoProductionPanel
        {...(noGenerationProps as unknown as React.ComponentProps<typeof VideoProductionPanel>)}
      />
    );

    expect(
      await screen.findByText(/music and sound effects are not included/i)
    ).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([input]) => String(input).includes('/ai/chapter-final-video/chapter-1'))
    ).toBe(true);
  }, 15000);
});

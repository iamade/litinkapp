import { apiClient, RequestOptions } from "../lib/api";

export type ProjectStatus = "draft" | "generating" | "review" | "completed" | "published";

export interface Project {
  id: string;
  title: string;
  project_type: "entertainment" | "training" | "advert" | "music_video";
  workflow_mode: "explorer_agentic" | "creator_interactive";
  status: ProjectStatus;
  created_at: string;
  updated_at: string;
  input_prompt?: string;
  source_material_url?: string;
  // KAN-395: Copyright capture + classification
  original_work_title?: string;
  original_work_author?: string;
  original_work_url?: string;
  rights_ownership?: "own" | "licensed" | "public_domain" | "unknown";
  rights_notes?: string;
  content_classification?: "original" | "fanfiction" | "adaptation" | "documentary";
  requires_attribution?: boolean;
  artifacts?: any[];
  content_terminology?: string;  // Film, Episode, Part, Chapter, or custom
  pipeline_steps?: string[];
  current_step?: string;
  output_type?: 'full_production' | 'trailer' | 'short_clip' | 'ad';
  trailer_config?: {
    target_duration_seconds?: number;
    tone?: string;
    style?: string;
    highlight_scene_ids?: string[];
    title_cards?: { series_name?: string; tagline?: string; cta_text?: string };
    music_mood?: string;
    aspect_ratio?: string;
  };
}

export interface IntentAnalysisResult {
  primary_intent: string;
  confidence: number;
  reasoning: string;
  suggested_mode: string;
  detected_pipeline: string[];
}

export interface StoryboardConfig {
  key_scene_images: Record<string, string>;  // scene_number (str) -> image_id
  deselected_images: string[];               // image IDs that are excluded (opt-OUT)
  image_order: Record<string, string[]>;     // scene_number (str) -> ordered list of image_ids
}

export interface UploadInitResponse {
  project_id: string;
  status: string;
}

export interface ProjectUploadStatus {
  status: "processing" | "completed" | "failed";
  stage?: string;
  progress: number;
  total_chapters?: number;
  chapters_processed?: number;
  error?: string;
  project?: Project;
}

export const projectService = {
  createProject: async (data: any) => {
    return await apiClient.post<Project>("/projects/", data);
  },

  createProjectFromUpload: async (
    files: File[],
    projectType: string,
    inputPrompt?: string,
    consultationConfig?: {
      content_terminology?: string;
      universe_name?: string;
      content_type?: string;
      // KAN-147: trailer intent persisted on the upload-create path.
      output_type?: string;
      trailer_config?: {
        target_duration_seconds?: number;
        tone?: string;
        style?: string;
      };
      consultation_data?: {
        conversation: Array<{ role: string; content: string }>;
        agreements: {
          universe_name?: string;
          phases?: any[];
          terminology?: string;
          content_type?: string;
        };
      };
    }
  ): Promise<UploadInitResponse> => {
    const formData = new FormData();
    files.forEach(file => {
      formData.append("files", file);
    });
    formData.append("project_type", projectType);
    if (inputPrompt) {
        formData.append("input_prompt", inputPrompt);
    }
    if (consultationConfig?.content_terminology) {
      formData.append("content_terminology", consultationConfig.content_terminology);
    }
    if (consultationConfig?.universe_name) {
      formData.append("universe_name", consultationConfig.universe_name);
    }
    if (consultationConfig?.content_type) {
      formData.append("content_type", consultationConfig.content_type);
    }
    // KAN-147: persist trailer intent on the upload-create path.
    if (consultationConfig?.output_type) {
      formData.append("output_type", consultationConfig.output_type);
    }
    if (consultationConfig?.trailer_config) {
      formData.append(
        "trailer_config",
        JSON.stringify(consultationConfig.trailer_config)
      );
    }
    if (consultationConfig?.consultation_data) {
      formData.append("consultation_data", JSON.stringify(consultationConfig.consultation_data));
    }

    return await apiClient.upload<UploadInitResponse>("/projects/upload", formData);
  },

  getProjectUploadStatus: async (projectId: string): Promise<ProjectUploadStatus> => {
    return await apiClient.get<ProjectUploadStatus>(`/projects/${projectId}/upload-status`);
  },

  getProjects: async () => {
    return await apiClient.get<Project[]>("/projects/");
  },

  getProject: async (id: string, options?: RequestOptions) => {
    return await apiClient.get<Project>(`/projects/${id}`, options);
  },

  generateSceneImage: async (
    projectId: string, 
    sceneNumber: number, 
    data: { 
      scene_description?: string; 
      style: string; 
      aspect_ratio: string; 
      custom_prompt?: string;
      script_id?: string;
      character_ids?: string[];
      character_image_urls?: string[];
    }
  ) => {
    return await apiClient.post<any>(
      `/chapters/${projectId}/images/scenes/${sceneNumber}`,
      data
    );
  },

  updateSceneDescription: async (
    chapterId: string,
    scriptId: string,
    sceneNumber: number,
    sceneDescription: string
  ) => {
    return await apiClient.put(
      `/chapters/${chapterId}/scripts/${scriptId}/scenes/${sceneNumber}`,
      { scene_description: sceneDescription }
    );
  },

  reorderScenes: async (
    chapterId: string,
    scriptId: string,
    sceneOrder: number[]
  ) => {
    return await apiClient.patch(
      `/chapters/${chapterId}/scripts/${scriptId}/reorder-scenes`,
      { scene_order: sceneOrder }
    );
  },

  getStoryboardConfig: async (
    chapterId: string,
    scriptId: string,
    options?: RequestOptions
  ): Promise<StoryboardConfig> => {
    return await apiClient.get<StoryboardConfig>(
      `/chapters/${chapterId}/scripts/${scriptId}/storyboard-config`,
      options
    );
  },

  saveStoryboardConfig: async (
    chapterId: string,
    scriptId: string,
    config: StoryboardConfig
  ): Promise<StoryboardConfig> => {
    return await apiClient.patch<StoryboardConfig>(
      `/chapters/${chapterId}/scripts/${scriptId}/storyboard-config`,
      config
    );
  },

  analyzeIntent: async (prompt: string, fileName?: string) => {
    return await apiClient.post<IntentAnalysisResult>("/projects/analyze-intent", {
      prompt,
      file_name: fileName,
    });
  },

  deleteProject: async (id: string) => {
    return await apiClient.delete(`/projects/${id}`);
  },

  updateProject: async (id: string, data: Partial<Project>) => {
    return await apiClient.patch<Project>(`/projects/${id}`, data);
  },
};

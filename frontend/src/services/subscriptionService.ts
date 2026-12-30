import { apiClient } from "../lib/api";

export interface SubscriptionTier {
  tier: "free" | "basic" | "standard" | "pro" | "premium" | "professional" | "enterprise";
  display_name: string;
  description?: string;
  monthly_price: number;
  monthly_credits?: number | null;  // KAN-310: served from backend constants
  stripe_price_id?: string;
  stripe_product_id?: string;
  monthly_video_limit: number | "unlimited";  // DEPRECATED: credit-only (KAN-265)
  video_quality: string;
  has_watermark: boolean;
  max_video_duration?: number | "unlimited";
  priority_processing: boolean;
  features: Record<string, unknown>;
  feature_highlights?: string[];
  display_order: number;
  is_active: boolean;
}

export interface UserSubscription {
  id: string;
  user_id: string;
  tier: "free" | "basic" | "standard" | "pro" | "premium" | "professional" | "enterprise";
  status: "active" | "cancelled" | "expired" | "past_due" | "trialing";
  stripe_customer_id?: string;
  stripe_subscription_id?: string;
  stripe_price_id?: string;
  monthly_video_limit: number | "unlimited";  // DEPRECATED: credit-only (KAN-265)
  video_quality: string;
  has_watermark: boolean;
  current_period_start?: string;
  current_period_end?: string;
  videos_generated_this_period: number;  // DEPRECATED: credit-only (KAN-265)
  next_billing_date?: string;
  cancel_at_period_end: boolean;
  cancelled_at?: string;
  created_at: string;
  updated_at: string;
}

export interface SubscriptionStatusResponse {
  plan: SubscriptionTier["tier"];
  tier: SubscriptionTier["tier"];
  status: "active" | "cancelled" | "expired" | "past_due" | "trialing";
  current_period_end?: string | null;
  cancel_at_period_end: boolean;
  source: string;
  stripe_subscription_id?: string | null;
}

export interface CheckoutSessionCreate {
  tier: "free" | "basic" | "standard" | "pro" | "premium" | "professional" | "enterprise";
  billing_period?: "monthly" | "annual";
  success_url: string;
  cancel_url: string;
}

export interface CheckoutSessionResponse {
  session_id: string;
  checkout_url: string;
}

export interface SubscriptionUsageStats {
  current_period_videos: number;
  effective_balance: number;
  available_credits: number;
  period_start?: string;
  period_end?: string;
}

export interface SubscriptionCancelRequest {
  immediate?: boolean;
  cancel_at_period_end?: boolean;
}

export interface SubscriptionCancelResponse {
  subscription_id: string;
  status: string;
  cancel_at_period_end: boolean;
  current_period_end?: number;
}

export interface WatermarkStatusResponse {
  tier: "free" | "basic" | "pro" | "premium" | "professional" | "enterprise";
  has_watermark: boolean;
  /** KAN-540: paid tiers may request the clean download; Free tier may not. */
  can_remove_watermark?: boolean;
  upgrade_tier?: "basic" | "pro" | "premium" | "professional" | "enterprise";
}

export interface DownloadStatusResponse {
  tier: "free" | "basic" | "pro" | "premium" | "professional" | "enterprise";
  can_download: boolean;
  downloads_used_today: number;
  daily_download_limit: number | "unlimited";
  downloads_remaining_today: number;
  allowed_qualities?: Array<"low" | "medium" | "high" | "ultra" | "web" | "custom">;
  upgrade_tier?: "basic" | "pro" | "premium" | "professional" | "enterprise";
}

export const subscriptionService = {
  // Get current user's subscription
  getCurrentSubscription: async (): Promise<UserSubscription> => {
    return apiClient.get<UserSubscription>("/subscriptions/current");
  },

  // Get canonical current subscription status
  getSubscriptionStatus: async (): Promise<SubscriptionStatusResponse> => {
    return apiClient.get<SubscriptionStatusResponse>("/subscriptions/status");
  },

  // Create Stripe checkout session
  createCheckoutSession: async (data: CheckoutSessionCreate): Promise<CheckoutSessionResponse> => {
    return apiClient.post<CheckoutSessionResponse>("/subscriptions/checkout", data);
  },

  // Get usage statistics
  getUsageStats: async (): Promise<SubscriptionUsageStats> => {
    return apiClient.get<SubscriptionUsageStats>("/subscriptions/usage");
  },

  // Get available subscription tiers
  getSubscriptionTiers: async (): Promise<SubscriptionTier[]> => {
    return apiClient.get<SubscriptionTier[]>("/subscriptions/tiers");
  },

  // Get watermark status for current user
  getWatermarkStatus: async (): Promise<WatermarkStatusResponse> => {
    return apiClient.get<WatermarkStatusResponse>("/subscriptions/watermark-status", { silent: true });
  },

  // Get download status for current user
  getDownloadStatus: async (): Promise<DownloadStatusResponse> => {
    return apiClient.get<DownloadStatusResponse>("/subscriptions/download-status", { silent: true });
  },

  // Cancel subscription
  cancelSubscription: async (data?: SubscriptionCancelRequest): Promise<SubscriptionCancelResponse> => {
    return apiClient.post<SubscriptionCancelResponse>("/subscriptions/cancel", data || {});
  },

  // Reactivate subscription
  reactivateSubscription: async (): Promise<{ message: string }> => {
    return apiClient.post<{ message: string }>("/subscriptions/reactivate", {});
  },

  // Check if user can generate video (credit-based)
  canGenerateVideo: async (): Promise<boolean> => {
    try {
      const usage = await subscriptionService.getUsageStats();
      return usage.available_credits > 0;
    } catch (error) {
      return false;
    }
  },

  // Get remaining credits for current user
  getRemainingVideos: async (): Promise<number> => {
    try {
      const usage = await subscriptionService.getUsageStats();
      return usage.available_credits;
    } catch (error) {
      return 0;
    }
  }
};

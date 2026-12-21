import { createApi, fetchBaseQuery } from "@reduxjs/toolkit/query/react";

export interface LocationAllocationPayload {
  country: string;
  region: string;
  city: string;
  allocated_leads: number;
}

export interface CreateOrderPayload {
  client: {
    name: string;
    email: string;
    phone?: string;
    channel?: string;
    referral_partner?: string;
  };
  request: {
    campaign_id?: string;
    country?: string;
    country_allocations?: Record<string, number>;
    location_allocations?: LocationAllocationPayload[];
    city?: string;
    limit: number;
    tier: number;
    currency?: string;
    segment?: string;
    sector?: string;
    offer_description?: string;
    target_roles?: string[];
    target_ciiu_codes?: string[];
    keywords_include?: string[];
    keywords_exclude?: string[];
    exclusions?: string[];
    directionality?: "vendor_to_clients" | "client_to_vendors";
    rfq_specifications?: string;
  };
}

export interface CreateOrderResponse {
  status: string;
  order_id: string;
  order_status: string;
  amount_in_cents?: number;
  amount_in_cents_cop?: number;
  total_price?: number;
  total_price_cop?: number;
  currency?: string;
  payment_currency?: string;
  exchange_rate?: number;
  message?: string;
}

export interface OrderStatusResponse {
  order_id: string;
  status: string;
  payment_status?: string;
  payment_currency?: string;
  currency?: string;
  limit?: number;
  total_qualified?: number;
  tier?: number;
  total_price_cop?: number;
  amount_in_cents?: number;
  amount_in_cents_cop?: number;
  exchange_rate?: number;
  client?: {
    name: string;
    email: string;
    phone?: string;
  };
  sample_leads?: Array<{
    company_name: string;
    nit?: string;
    decision_maker_name?: string;
    decision_maker_role?: string;
    email: string;
    phone?: string;
    intent_trigger?: string;
    solvency_tier?: string;
    underwriting_grade?: string;
    is_guarantee_replacement?: boolean;
  }>;
  replacement_claims?: Array<{
    claim_id: string;
    bounced_email: string;
    company_name?: string;
    reason?: string;
    claimed_at: string;
    replacement_count: number;
    replacement_leads: any[];
  }>;
  csv_download_url?: string;
  xlsx_download_url?: string;
  dossier_download_url?: string;
  pdf_download_url?: string;
  playbook?: any[];
  error_message?: string;
  created_at?: string;
  started_processing_at?: string;
  completed_at?: string;
  metrics?: {
    total_elapsed_seconds?: number;
    [key: string]: any;
  };
}

export interface PartnerProfile {
  partner_id: string;
  name: string;
  commission_rate: number;
  discount_rate: number;
  badge_text: string;
  default_campaign_id?: string;
  description?: string;
  active: boolean;
}

export interface PartnerResponse {
  status: string;
  partner: PartnerProfile;
}

export interface ReplacementClaimPayload {
  orderId: string;
  bounced_email: string;
  company_name?: string;
  reason?: string;
}

export interface ReplacementClaimResponse {
  status: string;
  message: string;
  claim_id: string;
  bounced_email: string;
  replacement_leads: any[];
  updated_total_leads: number;
}

export interface OrderQuoteResponse {
  status: string;
  order_id: string;
  shareable_url: string;
  order_status: string;
  created_at: string;
  client: {
    name: string;
    email: string;
    phone: string;
    channel: string;
  };
  scope: {
    campaign_id: string;
    offer_description: string;
    sectors: string;
    target_roles: string[];
    locations: Array<{ country?: string; region?: string; city: string; allocated_leads: number }>;
    total_leads: number;
    tier: number;
    tier_description: string;
    exclusions_count: number;
  };
  financials: {
    currency: string;
    amount_in_cents: number;
    total_price: number;
    unit_price: number;
    payment_status: string;
    guarantee: string;
  };
  is_approved_and_paid: boolean;
  sample_preview_count: number;
}

export interface ParseBriefPayload {
  prompt: string;
  client_id?: string;
  session_id?: string;
  force_fallback?: boolean;
}

export interface ProbeDepthPayload {
  prompt: string;
  country?: string;
  city?: string;
  explicit_directionality?: string;
}

export interface ProbeDepthResponse {
  status: string;
  target_city: string;
  country: string;
  sample_size: number;
  national_sample_size: number;
  recommended_max: number;
  is_sample_limited: boolean;
  advice_message: string;
  directionality: string;
  modality_label: string;
  ciiu_codes: string[];
  keywords: string[];
  detected_concept: string;
  business_understanding?: string;
}

export interface ParseBriefResponse {
  status: string;
  data: {
    query_id: string;
    directionality: "vendor_to_clients" | "client_to_vendors";
    sectors: string[];
    ciiu_codes: string[];
    roles: string[];
    locations: LocationAllocationPayload[];
    limit: number;
    tier: number;
    rfq_specifications?: string | null;
    keywords_include: string[];
    keywords_exclude: string[];
    discovered_tokens: Record<string, any>;
    confidence_score: number;
    source: string;
  };
}

export interface IntentProfileResponse {
  status: string;
  query: string;
  campaign_id: string;
  campaign_name: string;
  country: string;
  city: string;
  recommended_tier: number;
  recommended_limit: number;
  estimated_matches: number;
  matched_keywords: string[];
  directionality?: "vendor_to_clients" | "client_to_vendors";
  sectors?: string[];
  ciiu_codes?: string[];
  roles?: string[];
  locations?: LocationAllocationPayload[];
  rfq_specifications?: string | null;
  keywords_include?: string[];
  keywords_exclude?: string[];
  query_id?: string;
  sample_preview: {
    company_name: string;
    masked_nit: string;
    masked_decision_maker: string;
    title: string;
    masked_phone: string;
    masked_email: string;
    annual_revenue_range?: string;
    signals?: string;
    city?: string;
  };
  pricing: {
    tier: number;
    tier_name: string;
    unit_price_cop: number;
    volume: number;
    total_cop: number;
    currency: string;
    guarantee: string;
  };
  summary_message: string;
}

export interface TrmRatesResponse {
  status: string;
  base: string;
  rates_to_cop: Record<string, number>;
  trm_usd: number;
  trm_dop: number;
  timestamp: string;
}

export interface FxConvertResponse {
  status: string;
  from_currency: string;
  to_currency: string;
  original_amount: number;
  converted_amount: number;
  amount_in_cop: number;
  formatted: string;
  rate_used: number;
  trm_cop: number;
  timestamp: string;
}

export interface PricingCatalogResponse {
  status: string;
  currency: string;
  min_order_leads: number;
  tier_prices: Record<number, number>;
  tier_prices_cents: Record<number, number>;
  volume_discount_curve: Array<{ min_quantity: number; discount_percentage: number }>;
  products: any[];
}

export interface AdminRuntimeSetting {
  key: string;
  value: any;
  type: string;
  description: string;
  category?: string;
  group?: string;
  source?: string;
  default?: any;
  min?: number;
  max?: number;
}

export interface AdminSettingsResponse {
  status: string;
  settings: Record<string, AdminRuntimeSetting> | AdminRuntimeSetting[];
}

export interface AdminOrderItem {
  order_id: string;
  status: string;
  payment_status: string;
  client_name: string;
  client_email: string;
  country: string;
  city: string;
  campaign_id: string;
  tier: number;
  currency: string;
  directionality: string;
  requested_leads: number;
  verified_yield: number;
  yield_pct: number;
  gross_revenue_cop: number;
  estimated_api_cost_cop: number;
  net_margin_cop: number;
  net_margin_pct: number;
  created_at: string;
  completed_at: string;
  error_message: string;
  variable_costs?: Record<string, number> | null;
  prompt?: string;
}

export interface AdminPaginationMeta {
  page: number;
  page_size: number;
  total_items: number;
  total_pages: number;
}

export interface AdminOrdersAnalytics {
  by_status: Array<{ status: string; count: number; gross_revenue_cop: number }>;
  by_country: Array<{
    country: string;
    orders: number;
    avg_yield_pct: number;
    gross_revenue_cop: number;
    net_margin_cop: number;
  }>;
  daily_series: Array<{
    date: string;
    orders: number;
    gross_revenue_cop: number;
    estimated_cost_cop: number;
    net_margin_cop: number;
  }>;
}

export interface AdminOrdersSummary {
  total_orders: number;
  paid_orders: number;
  pending_hitl_orders: number;
  failed_orders: number;
  total_gross_revenue_cop: number;
  total_estimated_cost_cop: number;
  total_net_margin_cop: number;
  avg_yield_pct: number;
}

export interface AdminOrdersResponse {
  status: string;
  count?: number;
  summary: AdminOrdersSummary;
  pagination?: AdminPaginationMeta;
  analytics?: AdminOrdersAnalytics;
  orders: AdminOrderItem[];
}

export interface AdminHitlItem {
  review_id: string;
  order_id: string;
  country?: string;
  city?: string;
  prompt?: string;
  sector_id?: string;
  triggers?: string[];
  reason?: string;
  status: string;
  requested_limit?: number;
  delivered_count?: number;
  evaluated_count?: number;
  rejected_count?: number;
  created_at: string;
  summary_payload?: any;
  payload?: any;
}

export interface AdminHitlAnalytics {
  total_reviews: number;
  by_status: Record<string, number>;
  by_trigger: Array<{ trigger: string; count: number }>;
}

export interface AdminHitlListResponse {
  status: string;
  count?: number;
  items?: AdminHitlItem[];
  reviews?: AdminHitlItem[];
  pagination?: AdminPaginationMeta;
  analytics?: AdminHitlAnalytics;
}

export interface AdminHitlResolvePayload {
  reviewId: string;
  action: string;
  notes?: string;
  resolved_by?: string;
  override_data?: any;
}

export interface AdminAuthSessionResponse {
  status: string;
  authenticated: boolean;
  operator_email: string;
  expires_at?: string | null;
}

export interface AdminOtpRequestResponse {
  status: string;
  challenge_id: string;
  masked_email: string;
  expires_in_seconds: number;
  delivery_channel: "smtp" | "dev_console";
}

export interface AdminEnrichmentChannel {
  channel_id: string;
  channel_type: string;
  raw_value: string;
  verification_state: string;
  mx_host?: string | null;
  suppressed_opt_out: boolean;
  usage?: string | null;
}

export interface AdminEnrichmentCompany {
  company_id: string;
  tax_id: string;
  country: string;
  legal_name: string;
  trade_name: string;
  municipality: string;
  primary_ciiu: string;
  website_url: string;
  website_status: string;
  business_summary: string;
  semantic_confidence?: number | null;
  enrichment_priority: number;
  enrichment_status: string;
  enrichment_source: string;
  enriched_at?: string | null;
  email_count: number;
  phone_count: number;
  channels: AdminEnrichmentChannel[];
}

export interface AdminEnrichmentResponse {
  status: string;
  count: number;
  summary: {
    total_companies: number;
    enriched_total: number;
    enriched_pct: number;
    pending_total: number;
    no_website_confirmed_total: number;
    exhausted_90d_total: number;
    with_website_total: number;
    p0_queue_pending: number;
    enriched_last_24h: number;
    enriched_last_7d: number;
  };
  pagination: AdminPaginationMeta;
  analytics: {
    by_country: Array<{
      country: string;
      total: number;
      enriched: number;
      pending: number;
      no_website_confirmed: number;
      exhausted_90d: number;
      with_website: number;
    }>;
    by_source: Array<{ source: string; count: number }>;
  };
  companies: AdminEnrichmentCompany[];
}

export const michitoApi = createApi({
  reducerPath: "michitoApi",
  baseQuery: fetchBaseQuery({ baseUrl: "/api/v1", credentials: "include" }),
  tagTypes: ["Campaigns", "Order", "Partner", "TaxonomySectors", "TaxonomyRoles", "AdminSettings", "AdminOrders", "AdminHitl", "AdminEnrichment"],
  endpoints: (builder) => ({
    getPricingCatalog: builder.query<PricingCatalogResponse, string | void>({
      query: (currency = "COP") => `/pricing/catalog?currency=${currency || "COP"}`,
    }),
    getCampaigns: builder.query<{ status: string; count: number; campaigns: any[] }, void>({
      query: () => "/campaigns",
      providesTags: ["Campaigns"],
    }),
    getPartner: builder.query<PartnerResponse, string>({
      query: (partnerId) => `/partners/${partnerId}`,
      providesTags: (_result, _error, partnerId) => [{ type: "Partner", id: partnerId }],
    }),
    profileIntent: builder.mutation<IntentProfileResponse, { query: string; country?: string }>({
      query: (body) => ({
        url: "/intent/profile",
        method: "POST",
        body,
      }),
    }),
    parseBrief: builder.mutation<ParseBriefResponse, ParseBriefPayload>({
      query: (body) => ({
        url: "/prospecting/parse-brief",
        method: "POST",
        body,
      }),
    }),
    probeDepth: builder.mutation<ProbeDepthResponse, ProbeDepthPayload>({
      query: (body) => ({
        url: "/prospecting/probe-depth",
        method: "POST",
        body,
      }),
    }),
    createOrder: builder.mutation<CreateOrderResponse, CreateOrderPayload>({
      query: (body) => ({
        url: "/orders",
        method: "POST",
        body,
      }),
      invalidatesTags: ["Order"],
    }),
    getOrder: builder.query<OrderStatusResponse, string>({
      query: (orderId) => `/orders/${orderId}`,
      providesTags: (_result, _error, orderId) => [{ type: "Order", id: orderId }],
    }),
    getOrderQuote: builder.query<OrderQuoteResponse, string>({
      query: (orderId) => `/orders/${orderId}/quote`,
      providesTags: (_result, _error, orderId) => [{ type: "Order", id: orderId }],
    }),
    payOrder: builder.mutation<{ status: string; order: any }, string>({
      query: (orderId) => ({
        url: `/orders/${orderId}/pay`,
        method: "POST",
      }),
      invalidatesTags: (_result, _error, orderId) => [{ type: "Order", id: orderId }],
    }),
    claimLeadReplacement: builder.mutation<ReplacementClaimResponse, ReplacementClaimPayload>({
      query: ({ orderId, ...body }) => ({
        url: `/orders/${orderId}/claim-replacement`,
        method: "POST",
        body,
      }),
      invalidatesTags: (_result, _error, { orderId }) => [{ type: "Order", id: orderId }],
    }),
    getCampaignPresets: builder.query<{ status: string; total: number; presets: any[] }, void>({
      query: () => "/campaigns/presets",
    }),
    searchLocations: builder.query<{ status: string; total: number; locations: any[] }, { q?: string; country?: string; limit?: number }>({
      query: ({ q = "", country, limit = 20 }) => {
        const params = new URLSearchParams();
        if (q) params.append("q", q);
        if (country) params.append("country", country);
        if (limit) params.append("limit", limit.toString());
        return `/taxonomy/locations?${params.toString()}`;
      },
    }),
    validateLocation: builder.query<{ status: string; is_supported: boolean; location?: any; message: string }, string>({
      query: (name) => `/taxonomy/locations/validate?name=${encodeURIComponent(name)}`,
    }),
    searchRoles: builder.query<{ status: string; total: number; roles: any[] }, { q?: string; domain?: string; country?: string; limit?: number }>({
      query: ({ q = "", domain, country, limit = 20 }) => {
        const params = new URLSearchParams();
        if (q) params.append("q", q);
        if (domain) params.append("domain", domain);
        if (country) params.append("country", country);
        if (limit) params.append("limit", limit.toString());
        return `/taxonomy/roles?${params.toString()}`;
      },
      providesTags: ["TaxonomyRoles"],
    }),
    recordRoleUsage: builder.mutation<{ status: string; message: string }, { role_title: string }>({
      query: (body) => ({
        url: "/taxonomy/roles/usage",
        method: "POST",
        body,
      }),
    }),
    searchSectors: builder.query<{ status: string; total: number; sectors: any[] }, { q?: string; limit?: number }>({
      query: ({ q = "", limit = 30 }) => {
        const params = new URLSearchParams();
        if (q) params.append("q", q);
        if (limit) params.append("limit", limit.toString());
        return `/taxonomy/sectors?${params.toString()}`;
      },
      providesTags: ["TaxonomySectors"],
    }),
    createCustomTaxonomy: builder.mutation<
      { status: string; type: string; item: any },
      {
        type: "sector" | "role";
        name: string;
        country_code?: string;
        ciiu_codes?: string[];
        keywords?: string[];
        domain?: string;
        seniority?: string;
      }
    >({
      query: (body) => ({
        url: "/taxonomy/custom",
        method: "POST",
        body,
      }),
      invalidatesTags: (_result, _error, arg) =>
        arg.type === "sector" ? ["TaxonomySectors"] : ["TaxonomyRoles"],
    }),
    getTrmRates: builder.query<TrmRatesResponse, void>({
      query: () => "/fx/trm",
    }),
    convertFx: builder.query<FxConvertResponse, { amount: number; from?: string; to?: string }>({
      query: (params) => ({
        url: "/fx/convert",
        params: {
          amount: params.amount,
          from: params.from || "COP",
          to: params.to || "COP",
        },
      }),
    }),
    getAdminSession: builder.query<AdminAuthSessionResponse, void>({
      query: () => "/admin/auth/session",
    }),
    requestAdminOtp: builder.mutation<
      AdminOtpRequestResponse,
      { email: string; passphrase: string }
    >({
      query: (body) => ({
        url: "/admin/auth/request-otp",
        method: "POST",
        body,
      }),
    }),
    verifyAdminOtp: builder.mutation<
      AdminAuthSessionResponse,
      { challenge_id: string; email: string; code: string }
    >({
      query: (body) => ({
        url: "/admin/auth/verify-otp",
        method: "POST",
        body,
      }),
    }),
    logoutAdmin: builder.mutation<{ status: string; authenticated: boolean }, void>({
      query: () => ({
        url: "/admin/auth/logout",
        method: "POST",
      }),
    }),
    getAdminSettings: builder.query<AdminSettingsResponse, void>({
      query: () => "/admin/settings",
      providesTags: ["AdminSettings"],
    }),
    updateAdminSettings: builder.mutation<
      { status: string; settings: Record<string, AdminRuntimeSetting> | AdminRuntimeSetting[] },
      Record<string, any>
    >({
      query: (settings) => ({
        url: "/admin/settings",
        method: "PATCH",
        body: { settings },
      }),
      invalidatesTags: ["AdminSettings"],
    }),
    getAdminOrders: builder.query<
      AdminOrdersResponse,
      { status?: string; country?: string; search?: string; page?: number; page_size?: number; limit?: number } | void
    >({
      query: (params) => ({
        url: "/admin/orders",
        params: params || {},
      }),
      providesTags: ["AdminOrders"],
    }),
    getAdminHitl: builder.query<
      AdminHitlListResponse,
      { status?: string; page?: number; page_size?: number; limit?: number } | void
    >({
      query: (params) => ({
        url: "/admin/hitl",
        params: params || {},
      }),
      providesTags: ["AdminHitl"],
    }),
    resolveAdminHitl: builder.mutation<{ status: string }, AdminHitlResolvePayload>({
      query: ({ reviewId, ...body }) => ({
        url: `/admin/hitl/${reviewId}/resolve`,
        method: "POST",
        body,
      }),
      invalidatesTags: ["AdminHitl"],
    }),
    getAdminEnrichment: builder.query<
      AdminEnrichmentResponse,
      {
        country?: string;
        enrichment_status?: string;
        enrichment_source?: string;
        has_website?: string;
        search?: string;
        page?: number;
        page_size?: number;
      } | void
    >({
      query: (params) => ({
        url: "/admin/enrichment",
        params: params || {},
      }),
      providesTags: ["AdminEnrichment"],
    }),
    applyAdminEnrichmentAction: builder.mutation<
      { status: string; result: any },
      { companyId: string; action: "reject_domain" | "reset_pending" | "boost_p0" | "suppress_channel"; channel_id?: string }
    >({
      query: ({ companyId, ...body }) => ({
        url: `/admin/enrichment/${companyId}/action`,
        method: "POST",
        body,
      }),
      invalidatesTags: ["AdminEnrichment"],
    }),
  }),
});

export const {
  useGetPricingCatalogQuery,
  useLazyGetPricingCatalogQuery,
  useGetCampaignsQuery,
  useGetPartnerQuery,
  useLazyGetPartnerQuery,
  useProfileIntentMutation,
  useParseBriefMutation,
  useProbeDepthMutation,
  useCreateOrderMutation,
  useGetOrderQuery,
  useGetOrderQuoteQuery,
  useLazyGetOrderQuoteQuery,
  usePayOrderMutation,
  useClaimLeadReplacementMutation,
  useGetCampaignPresetsQuery,
  useSearchLocationsQuery,
  useLazySearchLocationsQuery,
  useValidateLocationQuery,
  useLazyValidateLocationQuery,
  useSearchRolesQuery,
  useLazySearchRolesQuery,
  useRecordRoleUsageMutation,
  useSearchSectorsQuery,
  useLazySearchSectorsQuery,
  useCreateCustomTaxonomyMutation,
  useGetTrmRatesQuery,
  useLazyGetTrmRatesQuery,
  useLazyConvertFxQuery,
  useLazyGetAdminSessionQuery,
  useRequestAdminOtpMutation,
  useVerifyAdminOtpMutation,
  useLogoutAdminMutation,
  useGetAdminSettingsQuery,
  useLazyGetAdminSettingsQuery,
  useUpdateAdminSettingsMutation,
  useGetAdminOrdersQuery,
  useGetAdminHitlQuery,
  useResolveAdminHitlMutation,
  useGetAdminEnrichmentQuery,
  useApplyAdminEnrichmentActionMutation,
} = michitoApi;


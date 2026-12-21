import React, { useState, useEffect } from "react";
import { useSelector } from "react-redux";
import {
  RefreshCw,
  Search,
  Database,
  Clock,
  Zap,
  Globe,
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Ban,
  RotateCcw,
  ArrowUpCircle,
  Mail,
  Phone,
  ShieldOff,
  CheckCircle2,
  Layers,
} from "lucide-react";
import { RootState } from "../../store";
import {
  useGetAdminEnrichmentQuery,
  useApplyAdminEnrichmentActionMutation,
  AdminEnrichmentCompany,
} from "../../store/api/michitoApi";
import { AdminPagination } from "./AdminPagination";

const COUNTRY_OPTIONS = ["CO", "DO", "EC"] as const;
const STATUS_OPTIONS = ["enriched", "pending", "no_website_confirmed", "exhausted_90d"] as const;
const SOURCE_OPTIONS = ["cross_registry", "dns_probe", "google_places", "osm_overpass"] as const;

const COUNTRY_FLAGS: Record<string, string> = {
  CO: "🇨🇴",
  DO: "🇩🇴",
  EC: "🇪🇨",
};

export const AdminEnrichmentTab: React.FC = () => {
  const { currentLanguage, dict } = useSelector((state: RootState) => state.language);
  const [searchInput, setSearchInput] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [countryFilter, setCountryFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [websiteFilter, setWebsiteFilter] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [toastMsg, setToastMsg] = useState("");

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
      setPage(1);
    }, 250);
    return () => clearTimeout(timer);
  }, [searchInput]);

  const { data, isLoading, isFetching, isError, refetch } = useGetAdminEnrichmentQuery({
    country: countryFilter || undefined,
    enrichment_status: statusFilter || undefined,
    enrichment_source: sourceFilter || undefined,
    has_website: websiteFilter || undefined,
    search: debouncedSearch || undefined,
    page,
    page_size: pageSize,
  });

  const [applyAction, { isLoading: isMutating }] = useApplyAdminEnrichmentActionMutation();

  const enrDict = dict.admin?.enrichment;
  const countriesDict = (dict.admin?.countries || {}) as Record<string, string>;
  const kpisDict = enrDict?.kpis;
  const chartsDict = enrDict?.charts;
  const cols = enrDict?.columns;
  const statusesMap = (enrDict?.statuses || {}) as Record<string, string>;
  const sourcesMap = (enrDict?.sources || {}) as Record<string, string>;
  const detailsDict = enrDict?.details;
  const locale = currentLanguage === "es_CO" ? "es-CO" : "en-US";

  const formatNum = (n: number) => new Intl.NumberFormat(locale).format(n);

  const formatStatus = (st: string) => statusesMap[st.toLowerCase()] || st.replace(/_/g, " ");
  const formatSource = (src: string) => {
    if (!src) return "—";
    const key = src.toLowerCase();
    return sourcesMap[key] || src;
  };

  const getStatusBadgeClass = (st: string) => {
    const s = st.toLowerCase();
    if (s === "enriched") return "badge-success";
    if (s === "no_website_confirmed") return "badge-primary";
    if (s === "pending") return "badge-warning";
    return "badge-neutral";
  };

  const runQaAction = async (
    companyId: string,
    action: "reject_domain" | "reset_pending" | "boost_p0" | "suppress_channel",
    channelId?: string
  ) => {
    setToastMsg("");
    try {
      await applyAction({ companyId, action, channel_id: channelId }).unwrap();
      setToastMsg(detailsDict?.actionSuccess || "QA action applied successfully.");
      refetch();
    } catch (err) {
      console.error("Failed to apply enrichment QA action:", err);
    }
  };

  const byCountry = data?.analytics?.by_country ?? [];
  const bySource = data?.analytics?.by_source ?? [];
  const maxSourceCount = Math.max(1, ...bySource.map((s) => s.count));
  const pagination = data?.pagination ?? {
    page,
    page_size: pageSize,
    total_items: data?.companies?.length ?? 0,
    total_pages: 1,
  };

  const renderCompanyDetails = (comp: AdminEnrichmentCompany) => (
    <tr className="admin-detail-row" data-testid={`enrichment-detail-${comp.company_id}`}>
      <td colSpan={8}>
        <div className="admin-detail-panel">
          <div className="admin-detail-grid">
            <div className="admin-detail-item">
              <span className="admin-hitl-meta-label">{detailsDict?.ciiu || "Primary CIIU"}</span>
              <span className="admin-hitl-meta-val admin-mono">{comp.primary_ciiu || "—"}</span>
            </div>
            <div className="admin-detail-item">
              <span className="admin-hitl-meta-label">{detailsDict?.confidence || "Semantic Confidence"}</span>
              <span className="admin-hitl-meta-val admin-tabular">
                {typeof comp.semantic_confidence === "number" ? `${comp.semantic_confidence}%` : "—"}
              </span>
            </div>
            <div className="admin-detail-item">
              <span className="admin-hitl-meta-label">{detailsDict?.priority || "Priority"}</span>
              <span className="admin-hitl-meta-val admin-mono">P{comp.enrichment_priority >= 100 ? "0" : comp.enrichment_priority >= 50 ? "1" : "2"} ({comp.enrichment_priority})</span>
            </div>
            <div className="admin-detail-item">
              <span className="admin-hitl-meta-label">{detailsDict?.websiteStatus || "Website Status"}</span>
              <span className="admin-hitl-meta-val admin-mono">{comp.website_status || "UNVERIFIED"}</span>
            </div>
          </div>

          <div className="admin-detail-block">
            <span className="admin-hitl-meta-label">{detailsDict?.summary || "AI Business Summary"}</span>
            <p className="admin-detail-text">
              {comp.business_summary || (
                <span className="admin-muted">{detailsDict?.noSummary || "No verified summary yet."}</span>
              )}
            </p>
          </div>

          <div className="admin-detail-block">
            <span className="admin-hitl-meta-label">
              {detailsDict?.channelsTitle || "Discovered Contact Channels"} ({comp.channels.length})
            </span>
            {comp.channels.length === 0 ? (
              <span className="admin-muted admin-detail-text">
                {detailsDict?.noChannels || "No email or phone channels linked yet."}
              </span>
            ) : (
              <div className="admin-channel-list">
                {comp.channels.map((ch) => (
                  <div
                    key={ch.channel_id}
                    className={`admin-channel-row ${ch.suppressed_opt_out ? "is-suppressed" : ""}`}
                  >
                    <div className="admin-channel-main">
                      {ch.channel_type === "email" ? (
                        <Mail className="w-3.5 h-3.5 admin-chart-icon" />
                      ) : (
                        <Phone className="w-3.5 h-3.5 admin-text-positive" />
                      )}
                      <span className="admin-mono">{ch.raw_value}</span>
                      <span className="admin-badge badge-neutral">{ch.verification_state}</span>
                      {ch.mx_host && <span className="admin-muted admin-mono">MX: {ch.mx_host}</span>}
                    </div>
                    <div>
                      {ch.suppressed_opt_out ? (
                        <span className="admin-badge badge-danger">
                          {detailsDict?.suppressed || "Suppressed (Opt-Out)"}
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="admin-btn admin-btn-xs admin-btn-dismiss"
                          disabled={isMutating}
                          onClick={() => runQaAction(comp.company_id, "suppress_channel", ch.channel_id)}
                        >
                          <ShieldOff className="w-3.5 h-3.5" />
                          <span>{detailsDict?.suppressBtn || "Suppress (Opt-Out)"}</span>
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="admin-qa-actions">
            <button
              type="button"
              className="admin-btn admin-btn-dismiss"
              disabled={isMutating}
              onClick={() => runQaAction(comp.company_id, "reject_domain")}
            >
              <Ban className="w-4 h-4" />
              <span>{detailsDict?.rejectDomainBtn || "Reject Bad Domain"}</span>
            </button>
            <button
              type="button"
              className="admin-btn admin-btn-refresh"
              disabled={isMutating}
              onClick={() => runQaAction(comp.company_id, "reset_pending")}
            >
              <RotateCcw className="w-4 h-4" />
              <span>{detailsDict?.resetPendingBtn || "Reset to Pending"}</span>
            </button>
            <button
              type="button"
              className="admin-btn admin-btn-approve"
              disabled={isMutating}
              onClick={() => runQaAction(comp.company_id, "boost_p0")}
            >
              <ArrowUpCircle className="w-4 h-4" />
              <span>{detailsDict?.boostP0Btn || "Boost to P0"}</span>
            </button>
          </div>
        </div>
      </td>
    </tr>
  );

  return (
    <section className="admin-enrichment-tab">
      <div className="admin-toolbar">
        <div className="admin-filters">
          <div className="admin-search-box">
            <Search className="w-4 h-4 admin-search-icon" />
            <input
              type="search"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder={enrDict?.searchPlaceholder || "Search by company, Tax ID, city, or domain..."}
              className="admin-search-input"
              aria-label={enrDict?.searchPlaceholder || "Search Lakehouse companies"}
            />
          </div>

          <select
            aria-label={countriesDict.all || "All Countries"}
            value={countryFilter}
            onChange={(e) => {
              setCountryFilter(e.target.value);
              setPage(1);
            }}
            className="admin-select"
          >
            <option value="">{countriesDict.all || "All Countries"}</option>
            {COUNTRY_OPTIONS.map((c) => (
              <option key={c} value={c}>
                {countriesDict[c] || c}
              </option>
            ))}
          </select>

          <select
            aria-label={enrDict?.allStatuses || "All Statuses"}
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value);
              setPage(1);
            }}
            className="admin-select"
          >
            <option value="">{enrDict?.allStatuses || "All Statuses"}</option>
            {STATUS_OPTIONS.map((st) => (
              <option key={st} value={st}>
                {formatStatus(st)}
              </option>
            ))}
          </select>

          <select
            aria-label={enrDict?.allSources || "All Sources"}
            value={sourceFilter}
            onChange={(e) => {
              setSourceFilter(e.target.value);
              setPage(1);
            }}
            className="admin-select"
          >
            <option value="">{enrDict?.allSources || "All Sources"}</option>
            {SOURCE_OPTIONS.map((src) => (
              <option key={src} value={src}>
                {formatSource(src)}
              </option>
            ))}
          </select>

          <select
            aria-label={enrDict?.websiteAll || "Website filter"}
            value={websiteFilter}
            onChange={(e) => {
              setWebsiteFilter(e.target.value);
              setPage(1);
            }}
            className="admin-select"
          >
            <option value="">{enrDict?.websiteAll || "Website: All"}</option>
            <option value="yes">{enrDict?.websiteYes || "With Website"}</option>
            <option value="no">{enrDict?.websiteNo || "No Website"}</option>
          </select>

          <select
            aria-label="Page size"
            value={pageSize}
            onChange={(e) => {
              setPageSize(Number(e.target.value));
              setPage(1);
            }}
            className="admin-select"
          >
            <option value={10}>10 {enrDict?.limitSuffix || "per page"}</option>
            <option value={20}>20 {enrDict?.limitSuffix || "per page"}</option>
            <option value={50}>50 {enrDict?.limitSuffix || "per page"}</option>
          </select>
        </div>

        <button
          type="button"
          onClick={() => refetch()}
          className="admin-btn admin-btn-refresh"
          disabled={isFetching}
        >
          <RefreshCw className={`w-4 h-4 ${isFetching ? "animate-spin" : ""}`} />
          <span>{enrDict?.refresh || "Refresh"}</span>
        </button>
      </div>

      {toastMsg && (
        <div className="admin-inline-toast" role="status">
          <CheckCircle2 className="w-4 h-4" />
          <span>{toastMsg}</span>
        </div>
      )}

      {isLoading && (
        <div className="admin-loading">{enrDict?.loading || "Loading Lakehouse audit..."}</div>
      )}
      {isError && (
        <div className="admin-error" role="alert">
          {enrDict?.error || "Error loading enrichment metrics."}
        </div>
      )}

      {!isLoading && !isError && data && (
        <>
          <div className="admin-kpi-container">
            <div className="admin-kpi-card kpi-sky">
              <div className="admin-kpi-header">
                <h4>{kpisDict?.totalCompanies || "Lakehouse Companies"}</h4>
                <Database className="w-4 h-4 admin-kpi-icon" />
              </div>
              <p className="admin-tabular">{formatNum(data.summary.total_companies)}</p>
              <span className="admin-kpi-sub admin-tabular">
                {kpisDict?.enrichedPct || "Enriched"}: {data.summary.enriched_pct}% ({formatNum(data.summary.enriched_total)})
              </span>
            </div>

            <div className="admin-kpi-card kpi-emerald">
              <div className="admin-kpi-header">
                <h4>{kpisDict?.enriched24h || "Enriched (24h)"}</h4>
                <Clock className="w-4 h-4 admin-kpi-icon" />
              </div>
              <p className="admin-tabular admin-text-positive">
                {formatNum(data.summary.enriched_last_24h)}
              </p>
              <span className="admin-kpi-sub admin-tabular">
                {kpisDict?.last7d || "Last 7 days"}: {formatNum(data.summary.enriched_last_7d)}
              </span>
            </div>

            <div className="admin-kpi-card kpi-amber">
              <div className="admin-kpi-header">
                <h4>{kpisDict?.p0Pending || "P0 Demand Queue"}</h4>
                <Zap className="w-4 h-4 admin-kpi-icon" />
              </div>
              <p className="admin-tabular">{formatNum(data.summary.p0_queue_pending)}</p>
              <span className="admin-kpi-sub admin-tabular">
                {kpisDict?.totalPending || "Total pending"}: {formatNum(data.summary.pending_total)}
              </span>
            </div>

            <div className="admin-kpi-card kpi-blue">
              <div className="admin-kpi-header">
                <h4>{kpisDict?.verifiedWebsites || "Verified Websites"}</h4>
                <Globe className="w-4 h-4 admin-kpi-icon" />
              </div>
              <p className="admin-tabular">{formatNum(data.summary.with_website_total)}</p>
              <span className="admin-kpi-sub admin-tabular">
                {kpisDict?.noWebsiteConfirmed || "Confirmed no-website"}: {formatNum(data.summary.no_website_confirmed_total)}
              </span>
            </div>
          </div>

          <div className="admin-charts-grid" data-testid="enrichment-charts-grid">
            {/* Country Coverage Stacked Bars */}
            <div className="admin-chart-card">
              <div className="admin-chart-header">
                <div className="admin-chart-title">
                  <Globe className="w-4 h-4 admin-chart-icon" />
                  <h4>{chartsDict?.coverageByCountry || "Enrichment Coverage by Country"}</h4>
                </div>
                <div className="admin-chart-legend">
                  <span className="admin-legend-item">
                    <span className="admin-legend-dot tone-emerald" />
                    {formatStatus("enriched")}
                  </span>
                  <span className="admin-legend-item">
                    <span className="admin-legend-dot tone-sky" />
                    {formatStatus("no_website_confirmed")}
                  </span>
                  <span className="admin-legend-item">
                    <span className="admin-legend-dot tone-amber" />
                    {formatStatus("pending")}
                  </span>
                </div>
              </div>

              <div className="admin-country-rows">
                {byCountry.map((c) => {
                  const tot = Math.max(1, c.total);
                  return (
                    <div key={c.country} className="admin-enr-country-item">
                      <div className="admin-trigger-bar-head">
                        <span>
                          {COUNTRY_FLAGS[c.country] || ""} <strong>{c.country}</strong>{" "}
                          <span className="admin-muted admin-tabular">({formatNum(c.total)})</span>
                        </span>
                        <span className="admin-tabular admin-muted">
                          {formatStatus("enriched")}: <strong>{formatNum(c.enriched)}</strong> · Web:{" "}
                          <strong>{formatNum(c.with_website)}</strong>
                        </span>
                      </div>
                      <div className="admin-stacked-bar">
                        {c.enriched > 0 && (
                          <div
                            className="admin-stacked-segment tone-emerald"
                            style={{ width: `${(c.enriched / tot) * 100}%` }}
                          />
                        )}
                        {c.no_website_confirmed > 0 && (
                          <div
                            className="admin-stacked-segment tone-sky"
                            style={{ width: `${(c.no_website_confirmed / tot) * 100}%` }}
                          />
                        )}
                        {c.pending > 0 && (
                          <div
                            className="admin-stacked-segment tone-amber"
                            style={{ width: `${(c.pending / tot) * 100}%` }}
                          />
                        )}
                        {c.exhausted_90d > 0 && (
                          <div
                            className="admin-stacked-segment tone-neutral"
                            style={{ width: `${(c.exhausted_90d / tot) * 100}%` }}
                          />
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Discovery Source Breakdown */}
            <div className="admin-chart-card">
              <div className="admin-chart-header">
                <div className="admin-chart-title">
                  <Layers className="w-4 h-4 admin-chart-icon" />
                  <h4>{chartsDict?.sourceBreakdown || "Discovery Sources"}</h4>
                </div>
              </div>

              {bySource.length === 0 ? (
                <div className="admin-chart-empty">
                  {chartsDict?.noSources || "No enriched sources recorded yet."}
                </div>
              ) : (
                <div className="admin-trigger-bars">
                  {bySource.slice(0, 6).map((item) => (
                    <div key={item.source} className="admin-trigger-bar-row">
                      <div className="admin-trigger-bar-head">
                        <span>{formatSource(item.source)}</span>
                        <strong className="admin-tabular">{formatNum(item.count)}</strong>
                      </div>
                      <div className="admin-bar-track">
                        <div
                          className="admin-bar-fill tone-sky"
                          style={{ width: `${Math.max(6, (item.count / maxSourceCount) * 100)}%` }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="admin-table-container">
            <table className="admin-table">
              <thead>
                <tr>
                  <th className="admin-col-expand" aria-label="Details" />
                  <th>{cols?.company || "Company / Tax ID"}</th>
                  <th>{cols?.location || "City / Country"}</th>
                  <th>{cols?.status || "Status"}</th>
                  <th>{cols?.website || "Website"}</th>
                  <th className="admin-col-num">{cols?.contacts || "Contacts"}</th>
                  <th>{cols?.source || "Source"}</th>
                  <th className="admin-col-num">{cols?.enrichedAt || "Updated"}</th>
                </tr>
              </thead>
              <tbody>
                {data.companies.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="admin-table-empty">
                      {enrDict?.noData || "No companies match these filters."}
                    </td>
                  </tr>
                ) : (
                  data.companies.map((comp) => {
                    const isExpanded = expandedId === comp.company_id;
                    return (
                      <React.Fragment key={comp.company_id}>
                        <tr
                          className={`admin-order-row ${isExpanded ? "is-expanded" : ""}`}
                          onClick={() =>
                            setExpandedId((prev) => (prev === comp.company_id ? null : comp.company_id))
                          }
                        >
                          <td className="admin-col-expand">
                            <button
                              type="button"
                              className="admin-row-expand-btn"
                              aria-expanded={isExpanded}
                              onClick={(e) => {
                                e.stopPropagation();
                                setExpandedId((prev) =>
                                  prev === comp.company_id ? null : comp.company_id
                                );
                              }}
                            >
                              {isExpanded ? (
                                <ChevronDown className="w-4 h-4" />
                              ) : (
                                <ChevronRight className="w-4 h-4" />
                              )}
                            </button>
                          </td>
                          <td>
                            <div className="admin-company-cell">
                              <strong>{comp.legal_name}</strong>
                              <span className="admin-mono admin-muted">{comp.tax_id}</span>
                            </div>
                          </td>
                          <td>
                            <span>{COUNTRY_FLAGS[comp.country] || ""}</span>{" "}
                            {comp.municipality || "—"} <span className="admin-muted">({comp.country})</span>
                          </td>
                          <td>
                            <span className={`admin-badge ${getStatusBadgeClass(comp.enrichment_status)}`}>
                              {formatStatus(comp.enrichment_status)}
                            </span>
                          </td>
                          <td className="admin-website-cell">
                            {comp.website_url ? (
                              <a
                                href={
                                  comp.website_url.startsWith("http")
                                    ? comp.website_url
                                    : `https://${comp.website_url}`
                                }
                                target="_blank"
                                rel="noopener noreferrer"
                                className="admin-ext-link"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <span>{comp.website_url.replace(/^https?:\/\//, "")}</span>
                                <ExternalLink className="w-3.5 h-3.5" />
                              </a>
                            ) : (
                              <span className="admin-muted">—</span>
                            )}
                          </td>
                          <td className="admin-col-num admin-tabular">
                            <span>{comp.email_count} @</span>{" "}
                            <span className="admin-muted">/ {comp.phone_count} tel</span>
                          </td>
                          <td className="admin-muted">{formatSource(comp.enrichment_source)}</td>
                          <td className="admin-col-num admin-tabular admin-muted">
                            {comp.enriched_at
                              ? new Date(comp.enriched_at).toLocaleDateString(locale, {
                                  month: "short",
                                  day: "numeric",
                                  year: "numeric",
                                })
                              : "—"}
                          </td>
                        </tr>
                        {isExpanded && renderCompanyDetails(comp)}
                      </React.Fragment>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>

          <AdminPagination
            page={pagination.page}
            pageSize={pagination.page_size}
            totalItems={pagination.total_items}
            totalPages={pagination.total_pages}
            onPageChange={(next) => {
              setPage(next);
              setExpandedId(null);
            }}
            disabled={isFetching}
          />
        </>
      )}
    </section>
  );
};

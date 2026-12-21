import React, { useState, useEffect } from "react";
import { useSelector } from "react-redux";
import {
  RefreshCw,
  ShoppingBag,
  TrendingUp,
  Cpu,
  Wallet,
  Search,
  ChevronDown,
  ChevronRight,
  BarChart3,
  Globe2,
} from "lucide-react";
import { RootState } from "../../store";
import { useGetAdminOrdersQuery, AdminOrderItem } from "../../store/api/michitoApi";
import { AdminPagination } from "./AdminPagination";

const ORDER_STATUS_OPTIONS = [
  "awaiting_payment",
  "pending_hitl_review",
  "intake_submitted",
  "processing",
  "paid",
  "completed",
  "failed",
] as const;

const COUNTRY_OPTIONS = ["CO", "DO", "EC"] as const;

const COUNTRY_FLAGS: Record<string, string> = {
  CO: "🇨🇴",
  DO: "🇩🇴",
  EC: "🇪🇨",
  MX: "🇲🇽",
  PE: "🇵🇪",
  CL: "🇨🇱",
};

function getStatusBarTone(status: string): string {
  const s = status.toLowerCase();
  if (s.includes("completed") || s.includes("paid") || s.includes("courtesy")) return "tone-emerald";
  if (s.includes("failed") || s.includes("error") || s.includes("cancelled")) return "tone-rose";
  if (s.includes("hitl") || s.includes("awaiting")) return "tone-amber";
  return "tone-sky";
}

export const AdminOrdersTab: React.FC = () => {
  const { currentLanguage, dict } = useSelector((state: RootState) => state.language);
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [countryFilter, setCountryFilter] = useState<string>("");
  const [searchInput, setSearchInput] = useState<string>("");
  const [debouncedSearch, setDebouncedSearch] = useState<string>("");
  const [page, setPage] = useState<number>(1);
  const [pageSize, setPageSize] = useState<number>(20);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
      setPage(1);
    }, 250);
    return () => clearTimeout(timer);
  }, [searchInput]);

  const { data, isLoading, isFetching, isError, refetch } = useGetAdminOrdersQuery({
    status: statusFilter || undefined,
    country: countryFilter || undefined,
    search: debouncedSearch || undefined,
    page,
    page_size: pageSize,
  });

  const ordersDict = dict.admin?.orders;
  const countriesDict = (dict.admin?.countries || {}) as Record<string, string>;
  const statusesMap = (ordersDict?.statuses || {}) as Record<string, string>;
  const cols = ordersDict?.columns;
  const chartsDict = ordersDict?.charts;
  const detailsDict = ordersDict?.details;
  const locale = currentLanguage === "es_CO" ? "es-CO" : "en-US";

  const formatCop = (value: number) => {
    return new Intl.NumberFormat(locale, {
      style: "currency",
      currency: "COP",
      maximumFractionDigits: 0,
    }).format(value);
  };

  const formatCompactCop = (value: number) => {
    if (Math.abs(value) >= 1_000_000) return `${(value / 1_000_000).toFixed(1)}M`;
    if (Math.abs(value) >= 1_000) return `${Math.round(value / 1_000)}k`;
    return `${Math.round(value)}`;
  };

  const formatStatusLabel = (status: string) => {
    const key = status.toLowerCase();
    return statusesMap[key] || status.replace(/_/g, " ");
  };

  const getStatusBadgeClass = (status: string) => {
    const s = status.toLowerCase();
    if (s.includes("completed") || s.includes("paid") || s.includes("courtesy")) return "badge-success";
    if (s.includes("failed") || s.includes("error") || s.includes("cancelled")) return "badge-danger";
    if (s.includes("hitl") || s.includes("awaiting")) return "badge-warning";
    return "badge-primary";
  };

  const handleStatusChange = (val: string) => {
    setStatusFilter(val);
    setPage(1);
  };

  const handleCountryChange = (val: string) => {
    setCountryFilter(val);
    setPage(1);
  };

  const handlePageSizeChange = (val: number) => {
    setPageSize(val);
    setPage(1);
  };

  const toggleExpand = (orderId: string) => {
    setExpandedId((prev) => (prev === orderId ? null : orderId));
  };

  const netMarginPositive = (data?.summary?.total_net_margin_cop ?? 0) >= 0;
  const pagination = data?.pagination ?? {
    page,
    page_size: pageSize,
    total_items: data?.orders?.length ?? 0,
    total_pages: 1,
  };

  // Fallback client-side analytics when backend mock omits analytics block
  const dailySeries = data?.analytics?.daily_series ?? [];
  const byStatus = data?.analytics?.by_status ?? [];
  const byCountry = data?.analytics?.by_country ?? [];
  const totalStatusCount = byStatus.reduce((acc, s) => acc + s.count, 0) || 1;
  const maxDailyVal = Math.max(
    1,
    ...dailySeries.map((d) => Math.max(d.gross_revenue_cop, d.estimated_cost_cop))
  );

  const renderRowDetails = (order: AdminOrderItem) => (
    <tr className="admin-detail-row" data-testid={`order-detail-${order.order_id}`}>
      <td colSpan={8}>
        <div className="admin-detail-panel">
          <div className="admin-detail-grid">
            <div className="admin-detail-item">
              <span className="admin-hitl-meta-label">{detailsDict?.coverage || "Coverage"}</span>
              <span className="admin-hitl-meta-val">
                {COUNTRY_FLAGS[order.country] || ""} {order.city || "—"} ({order.country || "CO"})
              </span>
            </div>
            <div className="admin-detail-item">
              <span className="admin-hitl-meta-label">{detailsDict?.tier || "Tier"}</span>
              <span className="admin-hitl-meta-val">Tier {order.tier || "—"}</span>
            </div>
            <div className="admin-detail-item">
              <span className="admin-hitl-meta-label">{detailsDict?.currency || "Original Currency"}</span>
              <span className="admin-hitl-meta-val admin-mono">{order.currency || "COP"}</span>
            </div>
            <div className="admin-detail-item">
              <span className="admin-hitl-meta-label">{detailsDict?.apiCost || "Est. AI/API Cost"}</span>
              <span className="admin-hitl-meta-val admin-tabular">
                {formatCop(order.estimated_api_cost_cop || 0)}
              </span>
            </div>
            {order.directionality && (
              <div className="admin-detail-item">
                <span className="admin-hitl-meta-label">{detailsDict?.directionality || "Direction"}</span>
                <span className="admin-hitl-meta-val admin-mono">{order.directionality}</span>
              </div>
            )}
            {order.campaign_id && (
              <div className="admin-detail-item">
                <span className="admin-hitl-meta-label">{detailsDict?.campaign || "Campaign"}</span>
                <span className="admin-hitl-meta-val admin-mono">{order.campaign_id}</span>
              </div>
            )}
          </div>

          {order.variable_costs && Object.keys(order.variable_costs).length > 0 && (
            <div className="admin-detail-block">
              <span className="admin-hitl-meta-label">
                {detailsDict?.costBreakdown || "Variable Cost Breakdown"}
              </span>
              <div className="admin-cost-chips">
                {Object.entries(order.variable_costs).map(([k, v]) => (
                  <span key={k} className="admin-cost-chip admin-tabular">
                    <span className="admin-muted">{k.replace(/_cop$/, "").replace(/_/g, " ")}:</span>{" "}
                    {formatCop(Number(v) || 0)}
                  </span>
                ))}
              </div>
            </div>
          )}

          {order.prompt && (
            <div className="admin-detail-block">
              <span className="admin-hitl-meta-label">{detailsDict?.prompt || "Brief / Offer"}</span>
              <p className="admin-detail-text">{order.prompt}</p>
            </div>
          )}

          {order.error_message && (
            <div className="admin-detail-block admin-detail-error">
              <span className="admin-hitl-meta-label">{detailsDict?.error || "Error Detail"}</span>
              <p className="admin-detail-text">{order.error_message}</p>
            </div>
          )}
        </div>
      </td>
    </tr>
  );

  return (
    <section className="admin-orders-tab">
      <div className="admin-toolbar">
        <div className="admin-filters">
          <div className="admin-search-box">
            <Search className="w-4 h-4 admin-search-icon" />
            <input
              type="search"
              value={searchInput}
              onChange={(e) => setSearchInput(e.target.value)}
              placeholder={ordersDict?.searchPlaceholder || "Search by ID, client, or city..."}
              className="admin-search-input"
              aria-label={ordersDict?.searchPlaceholder || "Search orders"}
            />
          </div>

          <select
            aria-label={ordersDict?.allStatuses || "All Statuses"}
            value={statusFilter}
            onChange={(e) => handleStatusChange(e.target.value)}
            className="admin-select"
          >
            <option value="">{ordersDict?.allStatuses || "All Statuses"}</option>
            {ORDER_STATUS_OPTIONS.map((st) => (
              <option key={st} value={st}>
                {formatStatusLabel(st)}
              </option>
            ))}
          </select>

          <select
            aria-label={countriesDict.all || "All Countries"}
            value={countryFilter}
            onChange={(e) => handleCountryChange(e.target.value)}
            className="admin-select"
          >
            <option value="">{countriesDict.all || "All Countries"}</option>
            {COUNTRY_OPTIONS.map((code) => (
              <option key={code} value={code}>
                {countriesDict[code] || code}
              </option>
            ))}
          </select>

          <select
            aria-label="Page size"
            value={pageSize}
            onChange={(e) => handlePageSizeChange(Number(e.target.value))}
            className="admin-select"
          >
            <option value={10}>10 {ordersDict?.limitSuffix || "per page"}</option>
            <option value={20}>20 {ordersDict?.limitSuffix || "per page"}</option>
            <option value={50}>50 {ordersDict?.limitSuffix || "per page"}</option>
          </select>
        </div>

        <button
          type="button"
          onClick={() => refetch()}
          className="admin-btn admin-btn-refresh"
          disabled={isFetching}
        >
          <RefreshCw className={`w-4 h-4 ${isFetching ? "animate-spin" : ""}`} />
          <span>{ordersDict?.refresh || "Refresh"}</span>
        </button>
      </div>

      {isLoading && (
        <div className="admin-loading">{ordersDict?.loading || "Loading orders..."}</div>
      )}
      {isError && (
        <div className="admin-error" role="alert">
          {ordersDict?.error || "Error loading orders."}
        </div>
      )}

      {!isLoading && !isError && data && (
        <>
          <div className="admin-kpi-container">
            <div className="admin-kpi-card kpi-sky">
              <div className="admin-kpi-header">
                <h4>{ordersDict?.totalOrders || "Total Orders"}</h4>
                <ShoppingBag className="w-4 h-4 admin-kpi-icon" />
              </div>
              <p className="admin-tabular">{data.summary.total_orders}</p>
              {typeof data.summary.avg_yield_pct === "number" && (
                <span className="admin-kpi-sub admin-tabular">
                  {ordersDict?.avgYield || "Avg. Yield"}: {data.summary.avg_yield_pct}%
                </span>
              )}
            </div>

            <div className="admin-kpi-card kpi-blue">
              <div className="admin-kpi-header">
                <h4>{ordersDict?.grossRevenue || "Gross Revenue"}</h4>
                <Wallet className="w-4 h-4 admin-kpi-icon" />
              </div>
              <p className="admin-tabular">{formatCop(data.summary.total_gross_revenue_cop)}</p>
            </div>

            <div className="admin-kpi-card kpi-amber">
              <div className="admin-kpi-header">
                <h4>{ordersDict?.estimatedCost || "Estimated AI/API Cost"}</h4>
                <Cpu className="w-4 h-4 admin-kpi-icon" />
              </div>
              <p className="admin-tabular">{formatCop(data.summary.total_estimated_cost_cop)}</p>
            </div>

            <div className={`admin-kpi-card ${netMarginPositive ? "kpi-emerald" : "kpi-rose"}`}>
              <div className="admin-kpi-header">
                <h4>{ordersDict?.netMargin || "Net Margin"}</h4>
                <TrendingUp className="w-4 h-4 admin-kpi-icon" />
              </div>
              <p
                className={`admin-tabular ${
                  netMarginPositive ? "admin-text-positive" : "admin-text-negative"
                }`}
              >
                {formatCop(data.summary.total_net_margin_cop)}
              </p>
            </div>
          </div>

          {(dailySeries.length > 0 || byStatus.length > 0 || byCountry.length > 0) && (
            <div className="admin-charts-grid" data-testid="orders-charts-grid">
              {/* Chart 1: Revenue vs AI/API Cost SVG Bar Chart */}
              <div className="admin-chart-card">
                <div className="admin-chart-header">
                  <div className="admin-chart-title">
                    <BarChart3 className="w-4 h-4 admin-chart-icon" />
                    <h4>{chartsDict?.revenueVsCost || "Revenue vs. AI/API Cost (COP)"}</h4>
                  </div>
                  <div className="admin-chart-legend">
                    <span className="admin-legend-item">
                      <span className="admin-legend-dot dot-sky" />
                      {chartsDict?.revenueLegend || "Gross Revenue"}
                    </span>
                    <span className="admin-legend-item">
                      <span className="admin-legend-dot dot-amber" />
                      {chartsDict?.costLegend || "AI/API Cost"}
                    </span>
                  </div>
                </div>

                {dailySeries.length === 0 ? (
                  <div className="admin-chart-empty">
                    {chartsDict?.noTrendData || "Not enough daily history to plot yet."}
                  </div>
                ) : (
                  <div className="admin-svg-wrap">
                    <svg
                      viewBox={`0 0 ${Math.max(360, dailySeries.length * 48 + 44)} 170`}
                      className="admin-svg-chart"
                      role="img"
                      aria-label={chartsDict?.revenueVsCost || "Revenue vs. AI/API Cost"}
                    >
                      {[0.25, 0.5, 0.75, 1].map((pct) => {
                        const y = 136 - pct * 116;
                        return (
                          <g key={pct}>
                            <line
                              x1="36"
                              y1={y}
                              x2={Math.max(360, dailySeries.length * 48 + 44) - 8}
                              y2={y}
                              className="admin-svg-grid"
                            />
                            <text x="32" y={y + 3} textAnchor="end" className="admin-svg-axis">
                              {formatCompactCop(maxDailyVal * pct)}
                            </text>
                          </g>
                        );
                      })}
                      {dailySeries.map((pt, idx) => {
                        const groupX = 46 + idx * 48;
                        const revH = Math.max(2, (pt.gross_revenue_cop / maxDailyVal) * 116);
                        const costH = Math.max(
                          pt.estimated_cost_cop > 0 ? 2 : 0,
                          (pt.estimated_cost_cop / maxDailyVal) * 116
                        );
                        const shortLabel = pt.date.slice(5);
                        return (
                          <g key={pt.date}>
                            <rect
                              x={groupX}
                              y={136 - revH}
                              width="14"
                              height={revH}
                              rx="3"
                              className="admin-svg-bar-rev"
                            >
                              <title>{`${pt.date}: ${chartsDict?.revenueLegend || "Gross"} ${formatCop(pt.gross_revenue_cop)} (${pt.orders})`}</title>
                            </rect>
                            <rect
                              x={groupX + 16}
                              y={136 - costH}
                              width="10"
                              height={costH}
                              rx="3"
                              className="admin-svg-bar-cost"
                            >
                              <title>{`${pt.date}: ${chartsDict?.costLegend || "Cost"} ${formatCop(pt.estimated_cost_cop)}`}</title>
                            </rect>
                            <text
                              x={groupX + 13}
                              y="154"
                              textAnchor="middle"
                              className="admin-svg-axis"
                            >
                              {shortLabel}
                            </text>
                          </g>
                        );
                      })}
                    </svg>
                  </div>
                )}
              </div>

              {/* Chart 2: Status Breakdown + Country Performance */}
              <div className="admin-chart-card">
                <div className="admin-chart-header">
                  <div className="admin-chart-title">
                    <Globe2 className="w-4 h-4 admin-chart-icon" />
                    <h4>{chartsDict?.statusBreakdown || "Order Status Breakdown"}</h4>
                  </div>
                </div>

                {byStatus.length > 0 && (
                  <div className="admin-status-breakdown">
                    <div className="admin-stacked-bar" role="presentation">
                      {byStatus.map((item) => (
                        <div
                          key={item.status}
                          className={`admin-stacked-segment ${getStatusBarTone(item.status)}`}
                          style={{ width: `${Math.max(4, (item.count / totalStatusCount) * 100)}%` }}
                          title={`${formatStatusLabel(item.status)}: ${item.count}`}
                        />
                      ))}
                    </div>
                    <div className="admin-status-pills">
                      {byStatus.map((item) => (
                        <span key={item.status} className="admin-status-stat admin-tabular">
                          <span className={`admin-legend-dot ${getStatusBarTone(item.status)}`} />
                          <span>{formatStatusLabel(item.status)}</span>
                          <strong>{item.count}</strong>
                        </span>
                      ))}
                    </div>
                  </div>
                )}

                {byCountry.length > 0 && (
                  <div className="admin-country-section">
                    <h5 className="admin-subchart-title">
                      {chartsDict?.countryPerformance || "Performance by Country"}
                    </h5>
                    <div className="admin-country-rows">
                      {byCountry.map((c) => (
                        <div key={c.country} className="admin-country-row">
                          <div className="admin-country-label">
                            <span>{COUNTRY_FLAGS[c.country] || ""}</span>
                            <strong>{c.country}</strong>
                            <span className="admin-muted admin-tabular">
                              {c.orders} {chartsDict?.ordersCount || "orders"}
                            </span>
                          </div>
                          <div className="admin-country-metrics admin-tabular">
                            <span className="admin-muted">
                              {chartsDict?.yieldShort || "Yield"} {c.avg_yield_pct}%
                            </span>
                            <span
                              className={
                                c.net_margin_cop >= 0
                                  ? "admin-text-positive"
                                  : "admin-text-negative"
                              }
                            >
                              {formatCop(c.net_margin_cop)}
                            </span>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>
          )}

          <div className="admin-table-container">
            <table className="admin-table">
              <thead>
                <tr>
                  <th className="admin-col-expand" aria-label="Details" />
                  <th>{cols?.id || "Order ID"}</th>
                  <th>{cols?.status || "Status"}</th>
                  <th>{cols?.client || "Client"}</th>
                  <th className="admin-col-num">{cols?.reqYield || "Req / Yield"}</th>
                  <th className="admin-col-num">{cols?.grossCop || "Gross (COP)"}</th>
                  <th className="admin-col-num">{cols?.margin || "Net Margin"}</th>
                  <th className="admin-col-num">{cols?.date || "Date"}</th>
                </tr>
              </thead>
              <tbody>
                {data.orders.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="admin-table-empty">
                      {ordersDict?.noData || "No orders found."}
                    </td>
                  </tr>
                ) : (
                  data.orders.map((order) => {
                    const rowMarginPositive = order.net_margin_cop >= 0;
                    const isExpanded = expandedId === order.order_id;
                    return (
                      <React.Fragment key={order.order_id}>
                        <tr
                          className={`admin-order-row ${isExpanded ? "is-expanded" : ""}`}
                          onClick={() => toggleExpand(order.order_id)}
                        >
                          <td className="admin-col-expand">
                            <button
                              type="button"
                              className="admin-row-expand-btn"
                              aria-expanded={isExpanded}
                              aria-label={
                                isExpanded
                                  ? detailsDict?.collapse || "Hide details"
                                  : detailsDict?.expand || "Inspect details"
                              }
                              onClick={(e) => {
                                e.stopPropagation();
                                toggleExpand(order.order_id);
                              }}
                            >
                              {isExpanded ? (
                                <ChevronDown className="w-4 h-4" />
                              ) : (
                                <ChevronRight className="w-4 h-4" />
                              )}
                            </button>
                          </td>
                          <td className="admin-mono admin-order-id" title={order.order_id}>
                            <span className="admin-order-flag">
                              {COUNTRY_FLAGS[order.country] || ""}
                            </span>{" "}
                            {order.order_id.length > 16
                              ? `${order.order_id.slice(0, 14)}…`
                              : order.order_id}
                          </td>
                          <td>
                            <span className={`admin-badge ${getStatusBadgeClass(order.status)}`}>
                              {formatStatusLabel(order.status)}
                            </span>
                          </td>
                          <td className="admin-client-email">{order.client_email || "—"}</td>
                          <td className="admin-col-num admin-tabular">
                            <span>{order.verified_yield}</span>
                            <span className="admin-muted"> / {order.requested_leads}</span>
                            <span className="admin-yield-pct"> ({order.yield_pct}%)</span>
                          </td>
                          <td className="admin-col-num admin-tabular">
                            {formatCop(order.gross_revenue_cop)}
                          </td>
                          <td
                            className={`admin-col-num admin-tabular ${
                              rowMarginPositive ? "admin-text-positive" : "admin-text-negative"
                            }`}
                          >
                            {formatCop(order.net_margin_cop)}{" "}
                            <span className="admin-muted">({order.net_margin_pct}%)</span>
                          </td>
                          <td className="admin-col-num admin-tabular admin-muted">
                            {order.created_at
                              ? new Date(order.created_at).toLocaleDateString(locale, {
                                  year: "numeric",
                                  month: "short",
                                  day: "numeric",
                                })
                              : "—"}
                          </td>
                        </tr>
                        {isExpanded && renderRowDetails(order)}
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

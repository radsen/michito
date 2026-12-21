import React, { useState } from "react";
import { useSelector } from "react-redux";
import {
  RefreshCw,
  CheckCircle2,
  XCircle,
  ChevronRight,
  Activity,
  AlertOctagon,
} from "lucide-react";
import { RootState } from "../../store";
import { useGetAdminHitlQuery, useResolveAdminHitlMutation } from "../../store/api/michitoApi";
import { AdminPagination } from "./AdminPagination";

const HITL_STATUS_OPTIONS = ["open", "resolved", "dismissed"] as const;

export const AdminHitlTab: React.FC = () => {
  const { currentLanguage, dict } = useSelector((state: RootState) => state.language);
  const [statusFilter, setStatusFilter] = useState<string>("open");
  const [page, setPage] = useState<number>(1);
  const [pageSize, setPageSize] = useState<number>(10);
  const [resolvingId, setResolvingId] = useState<string | null>(null);

  const { data, isLoading, isFetching, isError, refetch } = useGetAdminHitlQuery({
    status: statusFilter || undefined,
    page,
    page_size: pageSize,
  });
  const [resolveHitl, { isLoading: isResolving }] = useResolveAdminHitlMutation();

  const hitlDict = dict.admin?.hitl;
  const chartsDict = hitlDict?.charts;
  const statusesMap = (hitlDict?.statuses || {}) as Record<string, string>;
  const triggersMap = (hitlDict?.triggers || {}) as Record<string, string>;
  const locale = currentLanguage === "es_CO" ? "es-CO" : "en-US";

  const reviews = data?.items ?? data?.reviews ?? [];
  const pagination = data?.pagination ?? {
    page,
    page_size: pageSize,
    total_items: reviews.length,
    total_pages: 1,
  };
  const analytics = data?.analytics;
  const byStatus = analytics?.by_status ?? {};
  const totalAllReviews =
    (byStatus.open || 0) + (byStatus.resolved || 0) + (byStatus.dismissed || 0);
  const byTrigger = analytics?.by_trigger ?? [];
  const maxTriggerCount = Math.max(1, ...byTrigger.map((t) => t.count));

  const formatStatus = (status: string) => {
    const key = status.toLowerCase();
    return statusesMap[key] || status;
  };

  const formatTrigger = (trigger: string) => {
    const key = trigger.toLowerCase();
    return triggersMap[key] || trigger.replace(/_/g, " ");
  };

  const handleStatusChange = (val: string) => {
    setStatusFilter(val);
    setPage(1);
  };

  const handlePageSizeChange = (val: number) => {
    setPageSize(val);
    setPage(1);
  };

  const handleResolve = async (
    reviewId: string,
    action: "approve_exclusions" | "dismiss"
  ) => {
    setResolvingId(reviewId);
    try {
      await resolveHitl({
        reviewId,
        action,
        resolved_by: "admin_console",
      }).unwrap();
      refetch();
    } catch (err) {
      console.error("Failed to resolve HITL", err);
    } finally {
      setResolvingId(null);
    }
  };

  return (
    <section className="admin-hitl-tab">
      <div className="admin-toolbar">
        <div className="admin-filters">
          <select
            aria-label={hitlDict?.allStatuses || "All Statuses"}
            value={statusFilter}
            onChange={(e) => handleStatusChange(e.target.value)}
            className="admin-select"
          >
            <option value="">{hitlDict?.allStatuses || "All Statuses"}</option>
            {HITL_STATUS_OPTIONS.map((st) => (
              <option key={st} value={st}>
                {formatStatus(st)}
              </option>
            ))}
          </select>
          <select
            aria-label="Page size"
            value={pageSize}
            onChange={(e) => handlePageSizeChange(Number(e.target.value))}
            className="admin-select"
          >
            <option value={10}>10 {hitlDict?.limitSuffix || "per page"}</option>
            <option value={20}>20 {hitlDict?.limitSuffix || "per page"}</option>
            <option value={50}>50 {hitlDict?.limitSuffix || "per page"}</option>
          </select>
        </div>

        <button
          type="button"
          onClick={() => refetch()}
          className="admin-btn admin-btn-refresh"
          disabled={isFetching}
        >
          <RefreshCw className={`w-4 h-4 ${isFetching ? "animate-spin" : ""}`} />
          <span>{hitlDict?.refresh || "Refresh"}</span>
        </button>
      </div>

      {isLoading && (
        <div className="admin-loading">{hitlDict?.loading || "Loading HITL queue..."}</div>
      )}
      {isError && (
        <div className="admin-error" role="alert">
          {hitlDict?.error || "Error loading HITL queue."}
        </div>
      )}

      {!isLoading && !isError && data && (
        <>
          {analytics && (
            <div className="admin-charts-grid" data-testid="hitl-analytics-grid">
              <div className="admin-chart-card">
                <div className="admin-chart-header">
                  <div className="admin-chart-title">
                    <Activity className="w-4 h-4 admin-chart-icon" />
                    <h4>{chartsDict?.queueHealth || "HITL Queue Health"}</h4>
                  </div>
                </div>

                <div className="admin-hitl-health-counters">
                  {(["open", "resolved", "dismissed"] as const).map((st) => (
                    <button
                      key={st}
                      type="button"
                      className={`admin-health-chip ${statusFilter === st ? "active" : ""}`}
                      onClick={() => handleStatusChange(statusFilter === st ? "" : st)}
                    >
                      <span
                        className={`admin-legend-dot ${
                          st === "open"
                            ? "tone-amber"
                            : st === "resolved"
                            ? "tone-emerald"
                            : "tone-neutral"
                        }`}
                      />
                      <span>{formatStatus(st)}</span>
                      <strong className="admin-tabular">{byStatus[st] || 0}</strong>
                    </button>
                  ))}
                </div>

                {totalAllReviews > 0 && (
                  <div className="admin-stacked-bar" role="presentation">
                    {(byStatus.open || 0) > 0 && (
                      <div
                        className="admin-stacked-segment tone-amber"
                        style={{ width: `${((byStatus.open || 0) / totalAllReviews) * 100}%` }}
                      />
                    )}
                    {(byStatus.resolved || 0) > 0 && (
                      <div
                        className="admin-stacked-segment tone-emerald"
                        style={{ width: `${((byStatus.resolved || 0) / totalAllReviews) * 100}%` }}
                      />
                    )}
                    {(byStatus.dismissed || 0) > 0 && (
                      <div
                        className="admin-stacked-segment tone-neutral"
                        style={{ width: `${((byStatus.dismissed || 0) / totalAllReviews) * 100}%` }}
                      />
                    )}
                  </div>
                )}
              </div>

              <div className="admin-chart-card">
                <div className="admin-chart-header">
                  <div className="admin-chart-title">
                    <AlertOctagon className="w-4 h-4 admin-chart-icon" />
                    <h4>{chartsDict?.topTriggers || "Most Frequent Triggers"}</h4>
                  </div>
                </div>

                {byTrigger.length === 0 ? (
                  <div className="admin-chart-empty">
                    {chartsDict?.noTriggers || "No triggers in this view."}
                  </div>
                ) : (
                  <div className="admin-trigger-bars">
                    {byTrigger.slice(0, 5).map((item) => (
                      <div key={item.trigger} className="admin-trigger-bar-row">
                        <div className="admin-trigger-bar-head">
                          <span>{formatTrigger(item.trigger)}</span>
                          <strong className="admin-tabular">{item.count}</strong>
                        </div>
                        <div className="admin-bar-track">
                          <div
                            className="admin-bar-fill tone-amber"
                            style={{ width: `${Math.max(8, (item.count / maxTriggerCount) * 100)}%` }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          <div className="admin-hitl-list">
            {reviews.length === 0 ? (
              <div className="admin-hitl-empty">
                {hitlDict?.noData || "No reviews pending."}
              </div>
            ) : (
              reviews.map((review) => {
                const triggerList =
                  Array.isArray(review.triggers) && review.triggers.length > 0
                    ? review.triggers
                    : [review.reason || "exception_review"];
                const payloadObj = review.summary_payload ?? review.payload ?? {};
                const isCardResolving = isResolving && resolvingId === review.review_id;

                return (
                  <article key={review.review_id} className="admin-hitl-card">
                    <div className="admin-hitl-card-header">
                      <h5>
                        <span className="admin-muted">{hitlDict?.reviewId || "Review ID"}:</span>{" "}
                        <span className="admin-mono">{review.review_id}</span>
                      </h5>
                      <span
                        className={`admin-badge ${
                          review.status === "open"
                            ? "badge-warning"
                            : review.status === "dismissed"
                            ? "badge-neutral"
                            : "badge-success"
                        }`}
                      >
                        {formatStatus(review.status)}
                      </span>
                    </div>

                    <div className="admin-hitl-meta-grid">
                      <div className="admin-hitl-meta-item">
                        <span className="admin-hitl-meta-label">
                          {hitlDict?.orderId || "Order ID"}
                        </span>
                        <span className="admin-hitl-meta-val admin-mono">{review.order_id}</span>
                      </div>

                      {review.city && (
                        <div className="admin-hitl-meta-item">
                          <span className="admin-hitl-meta-label">
                            {hitlDict?.coverage || "Coverage"}
                          </span>
                          <span className="admin-hitl-meta-val">
                            {review.city} ({review.country || "CO"})
                          </span>
                        </div>
                      )}

                      {typeof review.requested_limit === "number" && (
                        <div className="admin-hitl-meta-item">
                          <span className="admin-hitl-meta-label">
                            {hitlDict?.yield || "Yield"}
                          </span>
                          <span className="admin-hitl-meta-val admin-tabular">
                            {review.delivered_count ?? 0} / {review.requested_limit}{" "}
                            <span className="admin-muted">
                              ({hitlDict?.evaluated || "Evaluated"}: {review.evaluated_count ?? 0},{" "}
                              {hitlDict?.rejected || "Rejected"}: {review.rejected_count ?? 0})
                            </span>
                          </span>
                        </div>
                      )}

                      <div className="admin-hitl-meta-item">
                        <span className="admin-hitl-meta-label">{hitlDict?.date || "Date"}</span>
                        <span className="admin-hitl-meta-val admin-tabular">
                          {review.created_at
                            ? new Date(review.created_at).toLocaleString(locale)
                            : "—"}
                        </span>
                      </div>
                    </div>

                    <div className="admin-hitl-triggers">
                      <span className="admin-hitl-meta-label">
                        {hitlDict?.reason || "Triggers"}:
                      </span>
                      <div className="admin-trigger-pills">
                        {triggerList.map((t) => (
                          <span key={t} className="admin-trigger-pill">
                            {formatTrigger(t)}
                          </span>
                        ))}
                      </div>
                    </div>

                    <details className="admin-hitl-payload">
                      <summary>
                        <ChevronRight className="w-3.5 h-3.5 admin-details-chevron" />
                        <span>{hitlDict?.payloadTitle || "Inspect technical payload (JSON)"}</span>
                      </summary>
                      <pre>{JSON.stringify(payloadObj, null, 2)}</pre>
                    </details>

                    {review.status === "open" && (
                      <div className="admin-hitl-actions">
                        <button
                          type="button"
                          className="admin-btn admin-btn-approve"
                          disabled={isResolving}
                          onClick={() => handleResolve(review.review_id, "approve_exclusions")}
                        >
                          <CheckCircle2 className="w-4 h-4" />
                          <span>
                            {isCardResolving
                              ? hitlDict?.resolving || "Processing..."
                              : hitlDict?.approveExclusions || "Approve Exclusions"}
                          </span>
                        </button>
                        <button
                          type="button"
                          className="admin-btn admin-btn-dismiss"
                          disabled={isResolving}
                          onClick={() => handleResolve(review.review_id, "dismiss")}
                        >
                          <XCircle className="w-4 h-4" />
                          <span>
                            {isCardResolving
                              ? hitlDict?.resolving || "Processing..."
                              : hitlDict?.dismiss || "Dismiss"}
                          </span>
                        </button>
                      </div>
                    )}
                  </article>
                );
              })
            )}
          </div>

          <AdminPagination
            page={pagination.page}
            pageSize={pagination.page_size}
            totalItems={pagination.total_items}
            totalPages={pagination.total_pages}
            onPageChange={setPage}
            disabled={isFetching}
          />
        </>
      )}
    </section>
  );
};

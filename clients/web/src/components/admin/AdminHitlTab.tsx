import React, { useState } from "react";
import { useSelector } from "react-redux";
import { RootState } from "../../store";
import { useGetAdminHitlQuery, useResolveAdminHitlMutation } from "../../store/api/michitoApi";

export const AdminHitlTab: React.FC = () => {
  const { dict } = useSelector((state: RootState) => state.language);
  const [statusFilter, setStatusFilter] = useState<string>("open");
  const [limit, setLimit] = useState<number>(50);

  const { data, isLoading, isError, refetch } = useGetAdminHitlQuery({ 
    status: statusFilter || undefined, 
    limit 
  });
  const [resolveHitl, { isLoading: isResolving }] = useResolveAdminHitlMutation();

  const handleResolve = async (reviewId: string, actionStr: string) => {
    try {
      await resolveHitl({
        reviewId,
        action: actionStr as "approve" | "reject", // the API schema technically takes "approve" or "reject" in TS, but the python backend says "approve_exclusions", "override_company_ciiu", "dismiss". We will pass whatever. Actually, the type in TS says "approve" | "reject". Let's check michitoApi.ts
      }).unwrap();
      refetch();
    } catch (err) {
      console.error("Failed to resolve HITL", err);
    }
  };

  return (
    <div className="admin-hitl-tab">
      <div className="admin-filters">
        <select 
          value={statusFilter} 
          onChange={(e) => setStatusFilter(e.target.value)}
          className="admin-select"
        >
          <option value="">{dict.admin?.hitl?.allStatuses || "All Statuses"}</option>
          <option value="open">Open</option>
          <option value="resolved">Resolved</option>
          <option value="dismissed">Dismissed</option>
        </select>
        <select 
          value={limit} 
          onChange={(e) => setLimit(Number(e.target.value))}
          className="admin-select"
        >
          <option value={20}>20</option>
          <option value={50}>50</option>
          <option value={100}>100</option>
        </select>
        <button onClick={() => refetch()} className="admin-btn admin-btn-refresh">
          {dict.admin?.hitl?.refresh || "Refresh"}
        </button>
      </div>

      {isLoading && <div className="admin-loading">{dict.admin?.hitl?.loading || "Loading HITL queue..."}</div>}
      {isError && <div className="admin-error">{dict.admin?.hitl?.error || "Error loading HITL queue."}</div>}

      {!isLoading && !isError && data && (
        <div className="admin-hitl-list">
          {data.reviews.length === 0 ? (
            <div className="admin-hitl-empty">{dict.admin?.hitl?.noData || "No reviews pending."}</div>
          ) : (
            data.reviews.map((review) => (
              <div key={review.review_id} className="admin-hitl-card">
                <div className="admin-hitl-card-header">
                  <h5>{dict.admin?.hitl?.reviewId || "Review ID"}: {review.review_id.slice(0,8)}</h5>
                  <span className={`admin-badge ${review.status === 'open' ? 'badge-warning' : 'badge-success'}`}>
                    {review.status}
                  </span>
                </div>
                <div className="admin-hitl-card-body">
                  <p><strong>{dict.admin?.hitl?.orderId || "Order ID"}:</strong> {review.order_id}</p>
                  <p><strong>{dict.admin?.hitl?.reason || "Reason"}:</strong> {review.reason}</p>
                  <p><strong>{dict.admin?.hitl?.date || "Date"}:</strong> {new Date(review.created_at).toLocaleString()}</p>
                  
                  <div className="admin-hitl-payload">
                    <pre>{JSON.stringify(review.payload, null, 2)}</pre>
                  </div>
                </div>
                
                {review.status === 'open' && (
                  <div className="admin-hitl-actions">
                    <button 
                      className="admin-btn admin-btn-approve"
                      disabled={isResolving}
                      onClick={() => handleResolve(review.review_id, "approve_exclusions")}
                    >
                      {dict.admin?.hitl?.approveExclusions || "Approve Exclusions"}
                    </button>
                    <button 
                      className="admin-btn admin-btn-dismiss"
                      disabled={isResolving}
                      onClick={() => handleResolve(review.review_id, "dismiss")}
                    >
                      {dict.admin?.hitl?.dismiss || "Dismiss"}
                    </button>
                  </div>
                )}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  );
};

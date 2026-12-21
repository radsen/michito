import React, { useState } from "react";
import { useSelector } from "react-redux";
import { RootState } from "../../store";
import { useGetAdminOrdersQuery } from "../../store/api/michitoApi";

export const AdminOrdersTab: React.FC = () => {
  const { dict } = useSelector((state: RootState) => state.language);
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [limit, setLimit] = useState<number>(50);

  const { data, isLoading, isError, refetch } = useGetAdminOrdersQuery({ 
    status: statusFilter || undefined, 
    limit 
  });

  const formatCop = (value: number) => {
    return new Intl.NumberFormat("es-CO", { style: "currency", currency: "COP" }).format(value);
  };

  const getStatusBadgeClass = (status: string) => {
    const s = status.toLowerCase();
    if (s.includes("completed") || s.includes("paid")) return "badge-success";
    if (s.includes("failed") || s.includes("error")) return "badge-danger";
    if (s.includes("hitl")) return "badge-warning";
    return "badge-primary";
  };

  return (
    <div className="admin-orders-tab">
      <div className="admin-filters">
        <select 
          value={statusFilter} 
          onChange={(e) => setStatusFilter(e.target.value)}
          className="admin-select"
        >
          <option value="">{dict.admin?.orders?.allStatuses || "All Statuses"}</option>
          <option value="pending_payment">Pending Payment</option>
          <option value="pending_hitl">Pending HITL</option>
          <option value="processing">Processing</option>
          <option value="completed">Completed</option>
          <option value="failed">Failed</option>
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
          {dict.admin?.orders?.refresh || "Refresh"}
        </button>
      </div>

      {isLoading && <div className="admin-loading">{dict.admin?.orders?.loading || "Loading orders..."}</div>}
      {isError && <div className="admin-error">{dict.admin?.orders?.error || "Error loading orders."}</div>}

      {!isLoading && !isError && data && (
        <>
          <div className="admin-kpi-container">
            <div className="admin-kpi-card">
              <h4>{dict.admin?.orders?.totalOrders || "Total Orders"}</h4>
              <p>{data.summary.total_orders}</p>
            </div>
            <div className="admin-kpi-card">
              <h4>{dict.admin?.orders?.grossRevenue || "Gross Revenue"}</h4>
              <p>{formatCop(data.summary.total_gross_revenue_cop)}</p>
            </div>
            <div className="admin-kpi-card">
              <h4>{dict.admin?.orders?.estimatedCost || "Estimated AI/API Cost"}</h4>
              <p>{formatCop(data.summary.total_estimated_cost_cop)}</p>
            </div>
            <div className="admin-kpi-card">
              <h4>{dict.admin?.orders?.netMargin || "Net Margin"}</h4>
              <p>{formatCop(data.summary.total_net_margin_cop)}</p>
            </div>
          </div>

          <div className="admin-table-container">
            <table className="admin-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Status</th>
                  <th>Client</th>
                  <th>Req / Yield</th>
                  <th>Gross (COP)</th>
                  <th>Margin</th>
                  <th>Date</th>
                </tr>
              </thead>
              <tbody>
                {data.orders.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="admin-table-empty">
                      {dict.admin?.orders?.noData || "No orders found."}
                    </td>
                  </tr>
                ) : (
                  data.orders.map((order) => (
                    <tr key={order.order_id}>
                      <td>{order.order_id.slice(0, 8)}...</td>
                      <td>
                        <span className={`admin-badge ${getStatusBadgeClass(order.status)}`}>
                          {order.status}
                        </span>
                      </td>
                      <td>{order.client_email}</td>
                      <td>{order.requested_leads} / {order.verified_yield} ({order.yield_pct}%)</td>
                      <td>{formatCop(order.gross_revenue_cop)}</td>
                      <td>{formatCop(order.net_margin_cop)} ({order.net_margin_pct}%)</td>
                      <td>{new Date(order.created_at).toLocaleDateString()}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
};

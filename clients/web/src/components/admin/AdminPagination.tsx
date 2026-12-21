import React from "react";
import { useSelector } from "react-redux";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { RootState } from "../../store";

interface AdminPaginationProps {
  page: number;
  pageSize: number;
  totalItems: number;
  totalPages: number;
  onPageChange: (nextPage: number) => void;
  disabled?: boolean;
}

function buildPageRange(current: number, total: number): Array<number | "ellipsis"> {
  if (total <= 7) {
    return Array.from({ length: total }, (_, i) => i + 1);
  }
  const pages: Array<number | "ellipsis"> = [1];
  if (current > 3) pages.push("ellipsis");
  const start = Math.max(2, current - 1);
  const end = Math.min(total - 1, current + 1);
  for (let p = start; p <= end; p++) {
    pages.push(p);
  }
  if (current < total - 2) pages.push("ellipsis");
  pages.push(total);
  return pages;
}

export const AdminPagination: React.FC<AdminPaginationProps> = ({
  page,
  pageSize,
  totalItems,
  totalPages,
  onPageChange,
  disabled = false,
}) => {
  const { dict } = useSelector((state: RootState) => state.language);
  const pDict = dict.admin?.pagination;

  if (totalItems === 0) return null;

  const startIdx = (page - 1) * pageSize + 1;
  const endIdx = Math.min(page * pageSize, totalItems);
  const pages = buildPageRange(page, totalPages);

  return (
    <nav className="admin-pagination" aria-label="Pagination" data-testid="admin-pagination">
      <div className="admin-pagination-summary admin-tabular">
        {pDict?.showing || "Showing"} <strong>{startIdx}–{endIdx}</strong>{" "}
        {pDict?.of || "of"} <strong>{totalItems}</strong>
      </div>

      <div className="admin-pagination-controls">
        <button
          type="button"
          className="admin-btn admin-page-btn"
          onClick={() => onPageChange(Math.max(1, page - 1))}
          disabled={disabled || page <= 1}
          aria-label={pDict?.prev || "Previous"}
        >
          <ChevronLeft className="w-4 h-4" />
          <span className="admin-hide-sm">{pDict?.prev || "Previous"}</span>
        </button>

        <div className="admin-page-numbers">
          {pages.map((entry, idx) =>
            entry === "ellipsis" ? (
              <span key={`e-${idx}`} className="admin-page-ellipsis">
                …
              </span>
            ) : (
              <button
                key={entry}
                type="button"
                className={`admin-page-num admin-tabular ${entry === page ? "active" : ""}`}
                onClick={() => onPageChange(entry)}
                disabled={disabled}
                aria-current={entry === page ? "page" : undefined}
              >
                {entry}
              </button>
            )
          )}
        </div>

        <span className="admin-page-mobile-indicator admin-tabular">
          {pDict?.page || "Page"} {page} / {totalPages}
        </span>

        <button
          type="button"
          className="admin-btn admin-page-btn"
          onClick={() => onPageChange(Math.min(totalPages, page + 1))}
          disabled={disabled || page >= totalPages}
          aria-label={pDict?.next || "Next"}
        >
          <span className="admin-hide-sm">{pDict?.next || "Next"}</span>
          <ChevronRight className="w-4 h-4" />
        </button>
      </div>
    </nav>
  );
};

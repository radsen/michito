import React, { useState, useEffect } from "react";
import { useSelector } from "react-redux";
import { RootState } from "../../store";
import { michitoApi, useLazyGetAdminSettingsQuery } from "../../store/api/michitoApi";
import { AdminSettingsTab } from "./AdminSettingsTab";
import { AdminOrdersTab } from "./AdminOrdersTab";
import { AdminHitlTab } from "./AdminHitlTab";
import { useDispatch } from "react-redux";

interface AdminConsolePageProps {
  onBack: () => void;
}

export const AdminConsolePage: React.FC<AdminConsolePageProps> = ({ onBack }) => {
  const { dict } = useSelector((state: RootState) => state.language);
  const dispatch = useDispatch();

  const [apiKey, setApiKey] = useState("");
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  
  const [activeTab, setActiveTab] = useState<"orders" | "hitl" | "controls">("orders");
  const [triggerGetAdminSettings, { isFetching }] = useLazyGetAdminSettingsQuery();

  useEffect(() => {
    const existingKey = sessionStorage.getItem("michito_admin_api_key");
    if (existingKey) {
      triggerGetAdminSettings()
        .unwrap()
        .then(() => setIsAuthenticated(true))
        .catch(() => {
          sessionStorage.removeItem("michito_admin_api_key");
          setIsAuthenticated(false);
        });
    }
  }, [triggerGetAdminSettings]);

  const handleLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!apiKey) return;
    setErrorMsg("");
    sessionStorage.setItem("michito_admin_api_key", apiKey);
    
    try {
      await triggerGetAdminSettings().unwrap();
      setIsAuthenticated(true);
      setApiKey("");
    } catch (err: any) {
      sessionStorage.removeItem("michito_admin_api_key");
      setErrorMsg(dict.admin?.loginError || "Invalid or unauthorized API key.");
    }
  };

  const handleSignOut = () => {
    sessionStorage.removeItem("michito_admin_api_key");
    setIsAuthenticated(false);
    dispatch(michitoApi.util.resetApiState());
  };

  if (!isAuthenticated) {
    return (
      <div className="admin-login-container">
        <button className="admin-back-btn" onClick={onBack}>
          ← {dict.common?.back || "Back"}
        </button>
        <div className="admin-login-card">
          <h2>{dict.admin?.loginTitle || "Operator Access"}</h2>
          <form onSubmit={handleLogin}>
            <input
              type="password"
              placeholder={dict.admin?.apiKeyPlaceholder || "Enter X-Admin-Api-Key..."}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              disabled={isFetching}
            />
            {errorMsg && <div className="admin-error">{errorMsg}</div>}
            <button type="submit" disabled={isFetching || !apiKey}>
              {isFetching ? "..." : dict.admin?.loginBtn || "Authenticate"}
            </button>
          </form>
        </div>
      </div>
    );
  }

  return (
    <div className="admin-console-layout">
      <header className="admin-header">
        <div className="admin-header-left">
          <button className="admin-back-btn" onClick={onBack}>
            ← {dict.common?.back || "Exit Admin"}
          </button>
          <h2>{dict.admin?.consoleTitle || "Admin Console"}</h2>
        </div>
        <div className="admin-tabs">
          <button 
            className={`admin-tab ${activeTab === "orders" ? "active" : ""}`}
            onClick={() => setActiveTab("orders")}
          >
            {dict.admin?.orders?.tabTitle || "Orders & Margin"}
          </button>
          <button 
            className={`admin-tab ${activeTab === "hitl" ? "active" : ""}`}
            onClick={() => setActiveTab("hitl")}
          >
            {dict.admin?.hitl?.tabTitle || "HITL Queue"}
          </button>
          <button 
            className={`admin-tab ${activeTab === "controls" ? "active" : ""}`}
            onClick={() => setActiveTab("controls")}
          >
            {dict.admin?.controlsTab || "Live Controls"}
          </button>
        </div>
        <div className="admin-header-right">
          <button className="admin-signout-btn" onClick={handleSignOut}>
            {dict.admin?.signOut || "Sign Out"}
          </button>
        </div>
      </header>
      <main className="admin-main">
        {activeTab === "orders" && <AdminOrdersTab />}
        {activeTab === "hitl" && <AdminHitlTab />}
        {activeTab === "controls" && <AdminSettingsTab />}
      </main>
    </div>
  );
};

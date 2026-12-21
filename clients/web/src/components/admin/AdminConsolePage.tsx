import React, { useState, useEffect } from "react";
import { useDispatch, useSelector } from "react-redux";
import {
  ArrowLeft,
  LogOut,
  Receipt,
  AlertTriangle,
  Sliders,
  Database,
  Globe,
  ShieldCheck,
  Mail,
  KeyRound,
  UserCheck,
} from "lucide-react";
import { RootState } from "../../store";
import { toggleLanguage } from "../../store/slices/languageSlice";
import {
  michitoApi,
  useLazyGetAdminSessionQuery,
  useRequestAdminOtpMutation,
  useVerifyAdminOtpMutation,
  useLogoutAdminMutation,
} from "../../store/api/michitoApi";
import { AdminSettingsTab } from "./AdminSettingsTab";
import { AdminOrdersTab } from "./AdminOrdersTab";
import { AdminHitlTab } from "./AdminHitlTab";
import { AdminEnrichmentTab } from "./AdminEnrichmentTab";

interface AdminConsolePageProps {
  onBack: () => void;
}

export const AdminConsolePage: React.FC<AdminConsolePageProps> = ({ onBack }) => {
  const { currentLanguage, dict } = useSelector((state: RootState) => state.language);
  const dispatch = useDispatch();

  const [email, setEmail] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [otpStep, setOtpStep] = useState(false);
  const [challengeId, setChallengeId] = useState("");
  const [maskedEmail, setMaskedEmail] = useState("");
  const [deliveryChannel, setDeliveryChannel] = useState<"smtp" | "dev_console">("smtp");
  const [otpCode, setOtpCode] = useState("");

  const [checkingSession, setCheckingSession] = useState(true);
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [operatorEmail, setOperatorEmail] = useState("");
  const [errorMsg, setErrorMsg] = useState("");

  const [activeTab, setActiveTab] = useState<"orders" | "hitl" | "enrichment" | "controls">("orders");

  const [triggerGetSession] = useLazyGetAdminSessionQuery();
  const [requestOtp, { isLoading: isRequestingOtp }] = useRequestAdminOtpMutation();
  const [verifyOtp, { isLoading: isVerifyingOtp }] = useVerifyAdminOtpMutation();
  const [logoutAdmin] = useLogoutAdminMutation();

  useEffect(() => {
    // Clean up any legacy sessionStorage secret from earlier prototype
    sessionStorage.removeItem("michito_admin_api_key");
    let mounted = true;
    triggerGetSession()
      .unwrap()
      .then((res) => {
        if (!mounted) return;
        setIsAuthenticated(true);
        setOperatorEmail(res.operator_email || "");
      })
      .catch(() => {
        if (!mounted) return;
        setIsAuthenticated(false);
      })
      .finally(() => {
        if (mounted) setCheckingSession(false);
      });
    return () => {
      mounted = false;
    };
  }, [triggerGetSession]);

  const handleToggleLang = () => {
    dispatch(toggleLanguage());
  };

  const handleRequestOtp = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!email.trim() || !passphrase.trim()) return;
    setErrorMsg("");

    try {
      const res = await requestOtp({
        email: email.trim(),
        passphrase: passphrase.trim(),
      }).unwrap();
      setChallengeId(res.challenge_id);
      setMaskedEmail(res.masked_email);
      setDeliveryChannel(res.delivery_channel);
      setOtpCode("");
      setOtpStep(true);
    } catch (err: any) {
      if (err?.status === 429) {
        setErrorMsg(dict.admin?.lockedError || err?.data?.detail || "Too many failed attempts.");
      } else {
        setErrorMsg(dict.admin?.loginError || "Invalid credentials or unauthorized operator.");
      }
    }
  };

  const handleVerifyOtp = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!otpCode.trim() || !challengeId) return;
    setErrorMsg("");

    try {
      const res = await verifyOtp({
        challenge_id: challengeId,
        email: email.trim(),
        code: otpCode.trim(),
      }).unwrap();
      setIsAuthenticated(true);
      setOperatorEmail(res.operator_email || email.trim());
      setPassphrase("");
      setOtpCode("");
      setOtpStep(false);
      setChallengeId("");
    } catch (err: any) {
      if (err?.status === 429) {
        setErrorMsg(dict.admin?.lockedError || err?.data?.detail || "Too many failed attempts.");
      } else {
        setErrorMsg(dict.admin?.otpError || err?.data?.detail || "Invalid or expired verification code.");
      }
    }
  };

  const handleResendOtp = async () => {
    if (!email.trim() || !passphrase.trim()) {
      setOtpStep(false);
      return;
    }
    setErrorMsg("");
    try {
      const res = await requestOtp({
        email: email.trim(),
        passphrase: passphrase.trim(),
      }).unwrap();
      setChallengeId(res.challenge_id);
      setMaskedEmail(res.masked_email);
      setDeliveryChannel(res.delivery_channel);
      setOtpCode("");
    } catch (err: any) {
      setErrorMsg(err?.data?.detail || dict.admin?.loginError || "Unable to resend code.");
    }
  };

  const handleSignOut = async () => {
    try {
      await logoutAdmin().unwrap();
    } catch {
      // Clear local state regardless
    }
    setIsAuthenticated(false);
    setOperatorEmail("");
    setOtpStep(false);
    setChallengeId("");
    setOtpCode("");
    setPassphrase("");
    dispatch(michitoApi.util.resetApiState());
  };

  const langLabel = currentLanguage === "es_CO" ? "🇨🇴 ES" : "🇺🇸 EN";

  if (checkingSession) {
    return (
      <div className="admin-login-container">
        <div className="admin-loading">{dict.admin?.sessionChecking || "Checking secure session..."}</div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return (
      <div className="admin-login-container">
        <div className="admin-login-topbar">
          <button type="button" className="admin-btn admin-btn-ghost" onClick={onBack}>
            <ArrowLeft className="w-4 h-4" />
            <span>{dict.admin?.backToPortal || dict.common?.back || "Back to Portal"}</span>
          </button>
          <button
            type="button"
            className="admin-lang-btn"
            onClick={handleToggleLang}
            aria-label="Switch Language"
            data-testid="admin-lang-toggle"
          >
            <Globe className="w-3.5 h-3.5" />
            <span>{langLabel}</span>
          </button>
        </div>

        <div className="admin-login-card">
          <div className="admin-login-brand">
            <img
              src="/michito-logo.png"
              alt="Michito"
              className="admin-brand-logo"
              width={48}
              height={48}
            />
            <span className="admin-ops-pill">
              <ShieldCheck className="w-3.5 h-3.5" />
              MICHITO {dict.admin?.opsBadge || "OPS"} • 2FA
            </span>
          </div>

          {!otpStep ? (
            <>
              <h2>{dict.admin?.loginTitle || "Operator Access"}</h2>
              <p className="admin-login-subtitle">
                {dict.admin?.loginSubtitle ||
                  "2-Factor Authentication (allowlisted email + operator passphrase + 6-digit email OTP)."}
              </p>

              <form onSubmit={handleRequestOtp} className="admin-login-form">
                <label htmlFor="admin-email-input" className="admin-input-label">
                  {dict.admin?.emailLabel || "Operator Email"}
                </label>
                <input
                  id="admin-email-input"
                  type="email"
                  autoComplete="username"
                  placeholder={dict.admin?.emailPlaceholder || "operator@chiketto.co"}
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  disabled={isRequestingOtp}
                  required
                />

                <label htmlFor="admin-api-key-input" className="admin-input-label">
                  {dict.admin?.apiKeyLabel || "Operator Passphrase"}
                </label>
                <input
                  id="admin-api-key-input"
                  type="password"
                  autoComplete="current-password"
                  placeholder={dict.admin?.apiKeyPlaceholder || "Enter admin passphrase..."}
                  value={passphrase}
                  onChange={(e) => setPassphrase(e.target.value)}
                  disabled={isRequestingOtp}
                  required
                />

                {errorMsg && (
                  <div className="admin-error" role="alert">
                    {errorMsg}
                  </div>
                )}

                <button
                  type="submit"
                  className="admin-btn admin-btn-primary admin-login-submit"
                  disabled={isRequestingOtp || !email.trim() || !passphrase.trim()}
                >
                  <Mail className="w-4 h-4" />
                  <span>
                    {isRequestingOtp
                      ? dict.admin?.authenticating || "Verifying..."
                      : dict.admin?.loginBtn || "Send 2FA Code"}
                  </span>
                </button>
              </form>
            </>
          ) : (
            <>
              <h2>{dict.admin?.otpTitle || "Two-Factor Verification"}</h2>
              <p className="admin-login-subtitle">
                {dict.admin?.otpSubtitle || "Enter the 6-digit verification code sent to"}{" "}
                <strong className="admin-mono">{maskedEmail || email}</strong>
              </p>

              {deliveryChannel === "dev_console" && (
                <div className="admin-dev-otp-notice" data-testid="dev-otp-notice">
                  {dict.admin?.otpDevNotice ||
                    "Local dev mode: check your FastAPI terminal output for the 6-digit code."}
                </div>
              )}

              <form onSubmit={handleVerifyOtp} className="admin-login-form">
                <label htmlFor="admin-otp-input" className="admin-input-label">
                  {dict.admin?.otpLabel || "6-Digit Code"}
                </label>
                <input
                  id="admin-otp-input"
                  type="text"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={6}
                  className="admin-otp-input"
                  placeholder={dict.admin?.otpPlaceholder || "000000"}
                  value={otpCode}
                  onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
                  disabled={isVerifyingOtp}
                  autoFocus
                  required
                />

                {errorMsg && (
                  <div className="admin-error" role="alert">
                    {errorMsg}
                  </div>
                )}

                <button
                  type="submit"
                  className="admin-btn admin-btn-primary admin-login-submit"
                  disabled={isVerifyingOtp || otpCode.length < 6}
                >
                  <KeyRound className="w-4 h-4" />
                  <span>
                    {isVerifyingOtp
                      ? dict.admin?.verifyingCode || "Verifying code..."
                      : dict.admin?.verifyCodeBtn || "Verify & Sign In"}
                  </span>
                </button>

                <div className="admin-otp-footer">
                  <button
                    type="button"
                    className="admin-link-btn"
                    onClick={() => {
                      setOtpStep(false);
                      setErrorMsg("");
                    }}
                  >
                    {dict.admin?.backToCredentials || "Change credentials"}
                  </button>
                  <button
                    type="button"
                    className="admin-link-btn"
                    onClick={handleResendOtp}
                    disabled={isRequestingOtp}
                  >
                    {dict.admin?.resendCode || "Resend code"}
                  </button>
                </div>
              </form>
            </>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="admin-console-layout">
      <header className="admin-header">
        <div className="admin-header-inner">
          <div className="admin-header-left">
            <div className="admin-brand-mark">
              <img
                src="/michito-logo.png"
                alt="Michito"
                className="admin-brand-logo-sm"
                width={32}
                height={32}
              />
              <div className="admin-brand-text">
                <h2>{dict.admin?.consoleTitle || "Admin Console"}</h2>
                <span className="admin-ops-badge">{dict.admin?.opsBadge || "OPS"}</span>
              </div>
            </div>
          </div>

          <nav className="admin-tabs" role="tablist" aria-label="Admin sections">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "orders"}
              className={`admin-tab ${activeTab === "orders" ? "active" : ""}`}
              onClick={() => setActiveTab("orders")}
            >
              <Receipt className="w-4 h-4" />
              <span>{dict.admin?.orders?.tabTitle || "Orders & Margin"}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "hitl"}
              className={`admin-tab ${activeTab === "hitl" ? "active" : ""}`}
              onClick={() => setActiveTab("hitl")}
            >
              <AlertTriangle className="w-4 h-4" />
              <span>{dict.admin?.hitl?.tabTitle || "HITL Queue"}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "enrichment"}
              className={`admin-tab ${activeTab === "enrichment" ? "active" : ""}`}
              onClick={() => setActiveTab("enrichment")}
            >
              <Database className="w-4 h-4" />
              <span>{dict.admin?.enrichment?.tabTitle || "Enrichment"}</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "controls"}
              className={`admin-tab ${activeTab === "controls" ? "active" : ""}`}
              onClick={() => setActiveTab("controls")}
            >
              <Sliders className="w-4 h-4" />
              <span>{dict.admin?.controlsTab || "Live Controls"}</span>
            </button>
          </nav>

          <div className="admin-header-right">
            {operatorEmail && (
              <span
                className="admin-operator-chip admin-hide-lg"
                title={operatorEmail}
                data-testid="admin-operator-chip"
              >
                <UserCheck className="w-3.5 h-3.5" />
                <span>{operatorEmail}</span>
              </span>
            )}
            <button
              type="button"
              className="admin-lang-btn"
              onClick={handleToggleLang}
              aria-label="Switch Language"
              data-testid="admin-lang-toggle"
            >
              <Globe className="w-3.5 h-3.5" />
              <span>{langLabel}</span>
            </button>
            <button
              type="button"
              className="admin-btn admin-btn-ghost"
              onClick={onBack}
            >
              <ArrowLeft className="w-4 h-4" />
              <span className="admin-hide-sm">
                {dict.admin?.backToPortal || dict.common?.back || "Back to Portal"}
              </span>
            </button>
            <button
              type="button"
              className="admin-btn admin-signout-btn"
              onClick={handleSignOut}
            >
              <LogOut className="w-4 h-4" />
              <span>{dict.admin?.signOut || "Sign Out"}</span>
            </button>
          </div>
        </div>
      </header>

      <main className="admin-main">
        {activeTab === "orders" && <AdminOrdersTab />}
        {activeTab === "hitl" && <AdminHitlTab />}
        {activeTab === "enrichment" && <AdminEnrichmentTab />}
        {activeTab === "controls" && <AdminSettingsTab />}
      </main>
    </div>
  );
};

import React, { useState, useEffect, useMemo } from "react";
import { useDispatch, useSelector } from "react-redux";
import { RootState } from "./store";
import { setPartner } from "./store/slices/partnerSlice";
import { setPartnerDiscountRate, setTrmRates } from "./store/slices/pricingSlice";
import { selectCampaign } from "./store/slices/campaignSlice";
import { useLazyGetPartnerQuery, useGetTrmRatesQuery } from "./store/api/michitoApi";
import { Navbar } from "./components/layout/Navbar";
import { Hero } from "./components/landing/Hero";
import { ComparisonTable } from "./components/landing/ComparisonTable";
import { HowItWorks } from "./components/landing/HowItWorks";
import { DeliverablesStandards } from "./components/landing/DeliverablesStandards";
import { PricingMatrix } from "./components/pricing/PricingMatrix";
import { OrderGenerator } from "./components/order/OrderGenerator";
import { BatchRequestWizard } from "./components/order/BatchRequestWizard";
import { ErrorBoundary } from "./components/common/ErrorBoundary";
import { TrackOrderPage } from "./components/tracker/TrackOrderPage";
import { TermsPage } from "./components/legal/TermsPage";
import { WompiCheckoutModal } from "./components/payment/WompiCheckoutModal";
import { Footer } from "./components/layout/Footer";
import { MobileStickyCta } from "./components/layout/MobileStickyCta";
import { AdminConsolePage } from "./components/admin/AdminConsolePage";

export const App: React.FC = () => {
  const dispatch = useDispatch();
  const { dict } = useSelector((state: RootState) => state.language);
  const partner = useSelector((state: RootState) => state.partner);
  const [triggerGetPartner] = useLazyGetPartnerQuery();
  const { data: trmData } = useGetTrmRatesQuery();

  useEffect(() => {
    if (trmData?.rates_to_cop) {
      dispatch(
        setTrmRates({
          USD: trmData.rates_to_cop.USD || trmData.trm_usd,
          DOP: trmData.rates_to_cop.DOP || trmData.trm_dop,
        })
      );
    }
  }, [trmData, dispatch]);

  const queryOrderId = useMemo(() => {
    try {
      const p = new URLSearchParams(window.location.search);
      return p.get("order_id") || p.get("quote") || p.get("approval") || undefined;
    } catch {
      return undefined;
    }
  }, []);

  const resolveCanonicalPath = (p: string): string => {
    if (p === "/rastrear" || p === "/track") return "/track";
    if (p === "/terminos" || p === "/terms") return "/terms";
    if (p === "/solicitar" || p === "/request") return "/request";
    if (p === "/admin") return "/admin";
    return p;
  };

  const [currentPath, setCurrentPath] = useState<string>(() => {
    try {
      const p = window.location.pathname;
      const canonical = resolveCanonicalPath(p);
      if (canonical === "/track" || canonical === "/terms" || canonical === "/request") return canonical;
      const urlParams = new URLSearchParams(window.location.search);
      if (urlParams.get("order_id") || urlParams.get("quote") || urlParams.get("approval")) return "/track";
    } catch {
      // fallback
    }
    if (window.location.pathname === "/admin") return "/admin";
    return "/";
  });

  useEffect(() => {
    const onPopState = () => {
      setCurrentPath(resolveCanonicalPath(window.location.pathname || "/"));
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const navigate = (path: string) => {
    if (path.startsWith("/#")) {
      const hash = path.substring(2);
      if (window.location.pathname !== "/") {
        window.history.pushState({}, "", "/");
        setCurrentPath("/");
      }
      setTimeout(() => {
        const el = document.getElementById(hash);
        if (el) {
          el.scrollIntoView({ behavior: "smooth" });
        }
      }, 60);
      return;
    }

    const canonical = resolveCanonicalPath(path);
    window.history.pushState({}, "", canonical);
    setCurrentPath(canonical);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  useEffect(() => {
    try {
      const urlParams = new URLSearchParams(window.location.search);
      const refParam =
        urlParams.get("ref") ||
        urlParams.get("partner") ||
        urlParams.get("referral");
      if (refParam) {
        triggerGetPartner(refParam)
          .unwrap()
          .then((data) => {
            if (data?.partner && data.partner.partner_id !== "direct") {
              dispatch(
                setPartner({
                  partnerId: data.partner.partner_id,
                  name: data.partner.name,
                  commissionRate: data.partner.commission_rate,
                  discountRate: data.partner.discount_rate,
                  badgeText: data.partner.badge_text,
                  defaultCampaignId: data.partner.default_campaign_id,
                  description: data.partner.description,
                })
              );
              if (data.partner.discount_rate > 0) {
                dispatch(setPartnerDiscountRate(data.partner.discount_rate));
              }
              if (data.partner.default_campaign_id) {
                dispatch(selectCampaign(data.partner.default_campaign_id));
              }
            }
          })
          .catch((err) => {
            console.warn("Could not resolve affiliate partner:", err);
          });
      }
    } catch (e) {
      console.warn("Error parsing partner referral query:", e);
    }
  }, [dispatch, triggerGetPartner]);

  if (currentPath === "/admin") {
    return (
      <div className="app-root admin-app-root">
        <ErrorBoundary fallbackTitle="Error al inicializar la Consola de Administración">
          <AdminConsolePage onBack={() => navigate("/")} />
        </ErrorBoundary>
      </div>
    );
  }

  return (
    <div className="app-root">
      {partner.isAffiliate && (
        <div className="partner-banner" data-testid="partner-banner">
          <span className="partner-banner-badge">{dict.common.officialAlliance || "ALIANZA OFICIAL"}</span>
          <span className="partner-banner-text">{partner.badgeText || partner.name}</span>
          {partner.discountRate > 0 && (
            <span className="partner-banner-discount">
              • {(partner.discountRate * 100).toFixed(0)}% {dict.common.offApplied || "OFF APLICADO"}
            </span>
          )}
        </div>
      )}

      <Navbar onNavigate={navigate} currentPath={currentPath} />

      <main>
        {currentPath === "/track" ? (
          <TrackOrderPage
            onBack={() => navigate("/")}
            initialOrderId={queryOrderId}
          />
        ) : currentPath === "/terms" ? (
          <TermsPage onBack={() => navigate("/")} />
        ) : currentPath === "/request" ? (
          <div style={{ minHeight: "80vh", paddingTop: 32, paddingBottom: 64 }}>
            <ErrorBoundary fallbackTitle="Error al inicializar el Asistente de Prospección">
              <BatchRequestWizard
                onBack={() => navigate("/")}
                onNavigateTrack={(orderId) => navigate(`/track?order_id=${orderId}`)}
              />
            </ErrorBoundary>
          </div>
        ) : (
          <>
            <Hero onNavigateRequest={() => navigate("/request")} />
            <HowItWorks />
            <ComparisonTable />
            <DeliverablesStandards onNavigateTerms={() => navigate("/terms")} />
            <PricingMatrix onNavigateRequest={() => navigate("/request")} />
          </>
        )}
      </main>

      <Footer onNavigate={navigate} />
      {currentPath === "/" && <MobileStickyCta onNavigateRequest={() => navigate("/request")} />}
      <WompiCheckoutModal />
    </div>
  );
};

export default App;

import React, { useState, useEffect, useMemo } from "react";
import { useDispatch, useSelector } from "react-redux";
import { RootState } from "../../store";
import {
  setBuyerInfo,
  startOrderSubmission,
  orderCreatedSuccess,
  orderFailed,
  resetOrder,
} from "../../store/slices/orderSlice";
import { setVolume, setCurrency } from "../../store/slices/pricingSlice";
import { selectCity } from "../../store/slices/campaignSlice";
import {
  useCreateOrderMutation,
  useProfileIntentMutation,
  useProbeDepthMutation,
  ProbeDepthResponse,
  useGetPricingCatalogQuery,
  useGetTrmRatesQuery,
} from "../../store/api/michitoApi";
import { SUPPORTED_COUNTRIES } from "../../config/countries";
import {
  Sparkles,
  Building2,
  Users,
  ShieldCheck,
  CheckCircle2,
  ArrowRight,
  ArrowLeft,
  RotateCcw,
  AlertCircle,
  HelpCircle,
  Sliders,
  ChevronDown,
  ChevronUp,
  Mail,
  Phone,
  User,
  MapPin,
  Check,
  Loader2,
  ExternalLink,
  ShoppingBag,
  Briefcase,
} from "lucide-react";

interface BatchRequestWizardProps {
  onBack?: () => void;
  onNavigateTrack?: (orderId: string) => void;
}

export const BatchRequestWizard: React.FC<BatchRequestWizardProps> = ({
  onBack,
  onNavigateTrack,
}) => {
  const dispatch = useDispatch();
  const { currentLanguage, dict } = useSelector((state: RootState) => state.language);
  const w = dict.wizard;
  const isEn = currentLanguage === "en_US";
  const { currency, trmRates } = useSelector((state: RootState) => state.pricing);
  const partner = useSelector((state: RootState) => state.partner);
  const { buyerName: reduxBuyerName, buyerEmail: reduxBuyerEmail, buyerPhone: reduxBuyerPhone } = useSelector((state: RootState) => state.order);

  const [currentStep, setCurrentStep] = useState<number>(1);

  // Step 1: Goal & Intent
  const [directionality, setDirectionality] = useState<"vendor_to_clients" | "client_to_vendors">("vendor_to_clients");
  const [searchMode, setSearchMode] = useState<"natural" | "guided">("natural");
  const [naturalBrief, setNaturalBrief] = useState<string>("");
  const [step1Error, setStep1Error] = useState<string | null>(null);
  const [selectedCountry, setSelectedCountry] = useState<string>("");
  const [selectedCity, setSelectedCity] = useState<string>("");
  const [explicitGeoConfirmed, setExplicitGeoConfirmed] = useState<boolean>(false);
  const [selectedSectorName, setSelectedSectorName] = useState<string>(
    isEn ? "Technology, Software & Cloud" : "Tecnología, Software y Cloud"
  );

  // Step 2: Batch Size, Tier & Geo-scope
  const [selectedVolume, setSelectedVolume] = useState<number>(100);
  const [selectedTier, setSelectedTier] = useState<number>(2);
  const [geoScope, setGeoScope] = useState<string>("metro_area");
  const [showAdvancedFilters, setShowAdvancedFilters] = useState<boolean>(false);
  const [targetRolesText, setTargetRolesText] = useState<string>(w.step2.targetRolesDefault);
  const [negativeExclusionsText, setNegativeExclusionsText] = useState<string>("");

  // Step 3: Contact Info
  const [buyerName, setBuyerName] = useState<string>(reduxBuyerName || "");
  const [buyerEmail, setBuyerEmail] = useState<string>(reduxBuyerEmail || "");
  const [buyerPhone, setBuyerPhone] = useState<string>(reduxBuyerPhone || "");
  const [clientErrors, setClientErrors] = useState<{ name?: string; email?: string; phone?: string }>({});

  // Step 4: Submission & State Tracking
  const [submittedOrderId, setSubmittedOrderId] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [isRecovering, setIsRecovering] = useState<boolean>(false);

  // RTK Query
  const [createOrderMutation, { isLoading: isSubmitting }] = useCreateOrderMutation();
  const [profileIntentMutation, { isLoading: isProfiling }] = useProfileIntentMutation();
  const [probeDepthMutation, { isLoading: isProbingDepth }] = useProbeDepthMutation();
  const [probeResult, setProbeResult] = useState<ProbeDepthResponse | null>(null);
  const { data: pricingCatalog } = useGetPricingCatalogQuery(currency || "COP");

  // Auto-populate phone prefix based on country
  useEffect(() => {
    if (!buyerPhone) {
      if (selectedCountry === "CO") setBuyerPhone("+57 ");
      else if (selectedCountry === "DO") setBuyerPhone("+1809 ");
      else if (selectedCountry === "EC") setBuyerPhone("+593 ");
    }
  }, [selectedCountry]);

  // Guided Mode fallback initialization
  useEffect(() => {
    if (searchMode === "guided" && !selectedCountry) {
      setSelectedCountry("CO");
      setSelectedCity("Bogotá");
    }
  }, [searchMode, selectedCountry]);

  // Dynamic Geographic & Spatial Intent Detection from NL Brief
  const detectedGeo = useMemo(() => {
    if (!naturalBrief.trim()) {
      return { country: null, city: null, isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: null };
    }
    const lower = naturalBrief.toLowerCase();

    // 0. Detect unsupported jurisdictions (Chile, Mexico, Argentina, Peru, Spain)
    if (/(santiago\s+de\s+chile|\bchile\b|\bm[eé]xico\b|\bcdmx\b|\bbuenos\s+aires\b|\bargentina\b|\blima\b|\bper[uú]\b|\bmadrid\b|\bespa[nñ]a\b)/i.test(lower)) {
      const unsuppName = /(chile|santiago de chile)/i.test(lower) ? "Chile 🇨🇱" : /(m[eé]xico|cdmx)/i.test(lower) ? "México" : /(argentina|buenos aires)/i.test(lower) ? "Argentina" : /(per[uú]|lima)/i.test(lower) ? "Perú" : "España";
      return { country: null, city: null, isAmbiguous: true, isHomonym: null, isUnsupported: true, unsupportedName: unsuppName, scope: "metro_area", label: null };
    }

    // 0.1 Detect solitary homonyms like 'Santiago'
    if (/\bsantiago\b/i.test(lower)) {
      if (/(santiago\s+de\s+cali|\bcali\b|valle\s+del\s+cauca)/i.test(lower)) {
        return { country: "CO", city: "Cali", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Cali, Colombia 🇨🇴" };
      }
      if (/(santiago\s+de\s+los\s+caballeros|rep[uú]blica\s+dominicana|dominicana|\brd\b)/i.test(lower)) {
        return { country: "DO", city: "Santiago de los Caballeros", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Santiago de los Caballeros, República Dominicana 🇩🇴" };
      }
      // Solitary ambiguous Santiago
      return { country: null, city: null, isAmbiguous: true, isHomonym: "santiago", isUnsupported: false, unsupportedName: null, scope: "metro_area", label: null };
    }

    // 1. Dominican Republic (including colloquial 'en todo republica', 'toda republica', 'RD')
    if (/(toda rep[uú]blica dominicana|todo rep[uú]blica dominicana|todo dominicana|toda dominicana|nivel nacional dominicana)/i.test(lower)) {
      return { country: "DO", city: "Cobertura Nacional (República Dominicana)", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "national", label: "República Dominicana (Nacional) 🇩🇴" };
    }
    if (/(toda rep[uú]blica|todo rep[uú]blica|en todo rep[uú]blica|en toda rep[uú]blica|\brd\b|rep[uú]blica dominicana|santo domingo|piantini|naco|bella vista|gazcue|zona colonial)/i.test(lower)) {
      const city = lower.includes("santiago") ? "Santiago de los Caballeros" : lower.includes("punta cana") ? "Punta Cana" : "Santo Domingo";
      return { country: "DO", city, isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: `${city}, República Dominicana 🇩🇴` };
    }

    // 2. Ecuador
    if (/(todo ecuador|toda ecuador|nivel nacional ecuador|cobertura nacional ecuador)/i.test(lower)) {
      return { country: "EC", city: "Cobertura Nacional (Ecuador)", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "national", label: "Ecuador (Nacional) 🇪🇨" };
    }
    if (/(ecuador|quito|guayaquil|cumbay[aá]|tumbaco|samborond[oó]n|urdesa|cuenca|ambato|manta)/i.test(lower)) {
      const city = lower.includes("guayaquil") || lower.includes("samborond") ? "Guayaquil" : lower.includes("cuenca") ? "Cuenca" : "Quito";
      return { country: "EC", city, isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: `${city}, Ecuador 🇪🇨` };
    }

    // 3. Colombia
    if (/(toda colombia|todo colombia|todo el pa[ií]s|nivel nacional colombia|cobertura nacional colombia)/i.test(lower)) {
      return { country: "CO", city: "Cobertura Nacional (Colombia)", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "national", label: "Colombia (Nacional) 🇨🇴" };
    }
    if (/(medellin|medellín|el poblado|poblado|laureles|bel[eé]n|envigado|itag[uü][ií]|bello|rionegro)/i.test(lower)) {
      return { country: "CO", city: "Medellín", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Medellín, Colombia 🇨🇴" };
    }
    if (/(bogota|bogotá|chapinero|usaqu[eé]n|chic[oó]|suba|fontib[oó]n|calle 100|calle 72|calle 26)/i.test(lower)) {
      return { country: "CO", city: "Bogotá", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Bogotá D.C., Colombia 🇨🇴" };
    }
    if (lower.includes("cali")) return { country: "CO", city: "Cali", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Cali, Colombia 🇨🇴" };
    if (lower.includes("barranquilla")) return { country: "CO", city: "Barranquilla", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Barranquilla, Colombia 🇨🇴" };
    if (lower.includes("cartagena")) return { country: "CO", city: "Cartagena", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Cartagena, Colombia 🇨🇴" };
    if (lower.includes("bucaramanga")) return { country: "CO", city: "Bucaramanga", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Bucaramanga, Colombia 🇨🇴" };
    if (lower.includes("pereira")) return { country: "CO", city: "Pereira", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Pereira, Colombia 🇨🇴" };
    if (lower.includes("manizales")) return { country: "CO", city: "Manizales", isAmbiguous: false, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: "Manizales, Colombia 🇨🇴" };

    // Ambiguity detection
    if (/(republica|república|el pa[ií]s|nacional)/i.test(lower)) {
      return { country: null, city: null, isAmbiguous: true, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "national", label: null };
    }

    return { country: null, city: null, isAmbiguous: naturalBrief.trim().length >= 12, isHomonym: null, isUnsupported: false, unsupportedName: null, scope: "metro_area", label: null };
  }, [naturalBrief]);

  useEffect(() => {
    if (searchMode === "natural" && !explicitGeoConfirmed) {
      if (detectedGeo.country && detectedGeo.city) {
        setSelectedCountry(detectedGeo.country);
        setSelectedCity(detectedGeo.city);
        if (detectedGeo.scope) setGeoScope(detectedGeo.scope);
      }
    }
  }, [searchMode, detectedGeo, explicitGeoConfirmed]);

  // Pre-set cities per country
  const countryCities: Record<string, string[]> = {
    CO: ["Cobertura Nacional (Colombia)", "Bogotá", "Medellín", "Cali", "Barranquilla", "Cartagena", "Bucaramanga", "Pereira", "Manizales"],
    DO: ["Cobertura Nacional (República Dominicana)", "Santo Domingo", "Santiago de los Caballeros", "Punta Cana"],
    EC: ["Cobertura Nacional (Ecuador)", "Quito", "Guayaquil", "Cuenca", "Ambato", "Manta"],
  };

  const industriesList = [
    { name: isEn ? "Technology, Software & Cloud" : "Tecnología, Software y Cloud", ciiu: "6201" },
    { name: isEn ? "Textile Manufacturing, Apparel & Footwear" : "Manufactura Textil, Confección y Calzado", ciiu: "1410" },
    { name: isEn ? "Wholesale Food Distribution" : "Distribución Mayorista de Alimentos", ciiu: "4631" },
    { name: isEn ? "Construction & Civil Engineering" : "Construcción y Obras Civiles", ciiu: "4111" },
    { name: isEn ? "Healthcare, Medical Supplies & Clinics" : "Salud, Insumos Médicos y Clínicas", ciiu: "8610" },
    { name: isEn ? "Private Security & Surveillance" : "Seguridad Privada y Vigilancia", ciiu: "8010" },
    { name: isEn ? "Logistics, Freight & Transport" : "Logística, Carga y Transporte", ciiu: "4923" },
    { name: isEn ? "B2B Services & Consulting" : "Servicios B2B y Consultoría", ciiu: "7020" },
  ];

  // Quick suggestion pills for natural brief
  const suggestionPills = [
    { label: w.step1.suggestions.softwareLabel, text: w.step1.suggestions.softwareText, country: "CO", city: "Bogotá" },
    { label: w.step1.suggestions.textileLabel, text: w.step1.suggestions.textileText, country: "CO", city: "Medellín" },
    { label: w.step1.suggestions.foodLabel, text: w.step1.suggestions.foodText, country: "CO", city: "Cali" },
    { label: w.step1.suggestions.constructionLabel, text: w.step1.suggestions.constructionText, country: "DO", city: "Santo Domingo" },
    { label: w.step1.suggestions.securityLabel, text: w.step1.suggestions.securityText, country: "EC", city: "Guayaquil" },
  ];

  // Price calculations based on pricing catalog or baseline fallbacks
  const briefLower = naturalBrief.toLowerCase();
  const hasClientTerm = /\bclientes?\b/i.test(briefLower);
  const hasProviderTerm = /\b(?:proveedores?|que\s+(?:vendan|hagan|distribuyan|suministren|presten|comercialicen)|donde\s+comprar|cotizar|comprar)\b/i.test(briefLower);
  const isAmbiguousIntent = searchMode === "natural" && hasClientTerm && hasProviderTerm;

  const getUnitRateCop = (tier: number) => {
    if (tier === 1) return 1500;
    if (tier === 2) return 6200;
    return 15000;
  };

  const getDiscountPercent = (volume: number) => {
    if (volume >= 1000) return 32;
    if (volume >= 500) return 25;
    if (volume >= 250) return 18;
    if (volume >= 100) return 10;
    if (volume >= 50) return 5;
    return 0;
  };

  const discountPct = getDiscountPercent(selectedVolume);
  const baseRateCop = getUnitRateCop(selectedTier);
  const discountedRateCop = Math.round(baseRateCop * (1 - discountPct / 100));
  const estimatedSubtotalCop = discountedRateCop * selectedVolume;

  // Validation
  const validateContactInfo = (): boolean => {
    const errors: { name?: string; email?: string; phone?: string } = {};
    if (!buyerName.trim() || buyerName.trim().length < 2) {
      errors.name = w.step3.errName;
    }
    const emailPattern = /^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$/;
    if (!buyerEmail.trim() || !emailPattern.test(buyerEmail.trim())) {
      errors.email = w.step3.errEmail;
    }
    const digits = buyerPhone.replace(/\D/g, "");
    if (!buyerPhone.trim() || digits.length < 7) {
      errors.phone = w.step3.errPhone;
    }
    setClientErrors(errors);
    return Object.keys(errors).length === 0;
  };

  // Step 1 Submission
  const handleProceedFromStep1 = async () => {
    let resolvedCity = selectedCity;
    let resolvedScope = geoScope;
    let resolvedCountry = selectedCountry;

    if (searchMode === "natural") {
      if (!naturalBrief.trim()) {
        setStep1Error(w.step1.errBrief);
        return;
      }
      setStep1Error(null);

      // 1. Resolve geography from detected intent or confirmed state
      if (detectedGeo.country && detectedGeo.city && !explicitGeoConfirmed) {
        resolvedCountry = detectedGeo.country;
        resolvedCity = detectedGeo.city;
        resolvedScope = detectedGeo.scope;
        setSelectedCountry(resolvedCountry);
        setSelectedCity(resolvedCity);
        setGeoScope(resolvedScope);
      }

      if (!resolvedCountry || !resolvedCity) {
        setStep1Error("Por favor selecciona o confirma el país de cobertura para tu búsqueda antes de continuar.");
        return;
      }

      const lower = naturalBrief.toLowerCase();

      // 2. Volume Detection
      const volMatch = lower.match(/\b(1000|500|250|100|50)\b/) || lower.match(/\b(\d{2,4})\s*(?:leads|contactos|clientes|empresas|cuentas|proveedores)\b/);
      if (volMatch) {
        const parsedVol = parseInt(volMatch[1], 10);
        if ([50, 100, 250, 500, 1000].includes(parsedVol)) {
          setSelectedVolume(parsedVol);
        } else if (parsedVol >= 750) {
          setSelectedVolume(1000);
        } else if (parsedVol >= 350) {
          setSelectedVolume(500);
        } else if (parsedVol >= 175) {
          setSelectedVolume(250);
        } else if (parsedVol >= 75) {
          setSelectedVolume(100);
        } else if (parsedVol >= 25) {
          setSelectedVolume(50);
        }
      }

      // 3. Tier Detection
      if (/ebitda|balance|financiero|solvencia|litigio|demanda|deuda|superintendencia|debida diligencia/i.test(lower)) {
        setSelectedTier(3);
      } else if (/whatsapp|correo|celular|m[oó]vil|directo|persona|contactarme/i.test(lower)) {
        setSelectedTier(2);
      } else if (/directorio|masivo|tier 1|base b[aá]sica|b[aá]sico|pbx/i.test(lower)) {
        setSelectedTier(1);
      }

      // 4. Pre-flight Live Universe Market Probe
      try {
        const probe = await probeDepthMutation({
          prompt: naturalBrief.trim(),
          country: resolvedCountry,
          city: resolvedCity,
          explicit_directionality: directionality,
        }).unwrap();
        if (probe && probe.status === "success") {
          setProbeResult(probe);
          if (probe.recommended_max && selectedVolume > probe.recommended_max && !resolvedCity.toLowerCase().includes("nacional")) {
            setSelectedVolume(probe.recommended_max);
          }
        }
      } catch (err) {
        console.warn("Probe depth non-blocking notice:", err);
      }
    } else {
      setStep1Error(null);
    }
    dispatch(selectCity(resolvedCity));
    setCurrentStep(2);
  };

  // Final Order Submission (Sub-50ms via BackgroundTasks)
  const handleSubmitOrder = async () => {
    if (!validateContactInfo()) return;
    setSubmitError(null);
    dispatch(setBuyerInfo({ name: buyerName.trim(), email: buyerEmail.trim().toLowerCase(), phone: buyerPhone.trim() }));
    dispatch(startOrderSubmission());

    const rolesList = targetRolesText
      .split(",")
      .map((r) => r.trim())
      .filter((r) => r.length > 0);

    const exclusionsList = negativeExclusionsText
      .split(",")
      .map((e) => e.trim())
      .filter((e) => e.length > 0);

    const isNationalScope = selectedCity.toLowerCase().includes("nacional") || geoScope === "national";
    const effectiveScope = isNationalScope ? "national" : geoScope;
    const effectiveCity = selectedCity.includes("Cobertura Nacional") ? "Nacional" : selectedCity;

    const payload = {
      client: {
        name: buyerName.trim(),
        email: buyerEmail.trim().toLowerCase(),
        phone: buyerPhone.trim(),
        channel: "web_portal",
        referral_partner: partner?.partnerId || "direct",
      },
      request: {
        campaign_id: "universal_prospecting",
        country: selectedCountry,
        city: effectiveCity,
        limit: selectedVolume,
        tier: selectedTier,
        currency: selectedCountry === "EC" ? "USD" : selectedCountry === "DO" ? "DOP" : "COP",
        offer_description: searchMode === "natural" ? naturalBrief.trim() : `${selectedSectorName} en ${selectedCity}`,
        target_roles: rolesList.length > 0 ? rolesList : ["Gerente General", "Director Comercial"],
        target_ciiu_codes: [],
        keywords_include: searchMode === "natural" ? [naturalBrief.trim()] : [selectedSectorName],
        keywords_exclude: exclusionsList,
        directionality: directionality,
        rfq_specifications: directionality === "client_to_vendors" ? naturalBrief : undefined,
        geographic_scope: effectiveScope,
      },
    };

    try {
      const res = await createOrderMutation(payload).unwrap();
      if (res && res.status === "success") {
        setSubmittedOrderId(res.order_id);
        dispatch(
          orderCreatedSuccess({
            orderId: res.order_id,
            status: res.order_status,
            totalAmountInCents: res.amount_in_cents_cop || estimatedSubtotalCop * 100,
            totalLeadsTarget: selectedVolume,
          })
        );
        setCurrentStep(4);
      } else {
        const errorMsg = res?.message || "No se pudo registrar la solicitud. Por favor intenta nuevamente.";
        setSubmitError(errorMsg);
        dispatch(orderFailed(errorMsg));
      }
    } catch (err: any) {
      console.warn("Order submission network hiccup:", err);
      // Graceful error recovery: Do not show broken failure; provide clear recovery path
      const detail = err?.data?.detail || err?.message || "Hubo una pequeña demora en la respuesta del servidor.";
      setSubmitError(detail);
      setIsRecovering(true);
    }
  };

  const handleReset = () => {
    dispatch(resetOrder());
    setSubmittedOrderId(null);
    setSubmitError(null);
    setCurrentStep(1);
  };

  return (
    <div className="wizard-container" style={{ maxWidth: 860, margin: "0 auto", padding: "24px 16px" }}>
      {/* Step Header Indicator */}
      <div className="wizard-progress-bar" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 32, position: "relative" }}>
        {[
          { num: 1, label: w.steps.step1 },
          { num: 2, label: w.steps.step2 },
          { num: 3, label: w.steps.step3 },
        ].map((s) => (
          <div
            key={s.num}
            style={{
              display: "flex",
              alignItems: "center",
              gap: 8,
              opacity: currentStep === s.num ? 1 : currentStep > s.num ? 0.9 : 0.45,
              fontWeight: currentStep === s.num ? 600 : 400,
              color: currentStep === s.num ? "#38bdf8" : currentStep > s.num ? "#10b981" : "#94a3b8",
            }}
          >
            <div
              style={{
                width: 28,
                height: 28,
                borderRadius: "50%",
                background: currentStep > s.num ? "#10b981" : currentStep === s.num ? "#0284c7" : "#1e293b",
                color: "#ffffff",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                fontSize: 13,
                fontWeight: 600,
              }}
            >
              {currentStep > s.num ? <Check style={{ width: 14, height: 14 }} /> : s.num}
            </div>
            <span style={{ fontSize: "0.875rem" }}>{s.label}</span>
          </div>
        ))}
      </div>

      {/* STEP 1: OBJECTIVE & BRIEF */}
      {currentStep === 1 && (
        <div className="wizard-card" style={{ background: "#0f172a", border: "1px solid #1e293b", borderRadius: 16, padding: "32px 24px" }}>
          <div style={{ marginBottom: 24 }}>
            <span style={{ fontSize: "0.75rem", textTransform: "uppercase", letterSpacing: 1, color: "#38bdf8", fontWeight: 700 }}>
              {w.step1.kicker}
            </span>
            <h2 style={{ fontSize: "1.5rem", fontWeight: 700, color: "#f8fafc", marginTop: 4, marginBottom: 8 }}>
              {w.step1.title}
            </h2>
            <p style={{ color: "#94a3b8", fontSize: "0.9rem" }}>
              {w.step1.subtitle}
            </p>
          </div>

          {/* Goal Toggle (Quiero Vender vs Quiero Comprar) */}
          <div style={{ marginBottom: 24 }}>
            <label style={{ display: "block", fontSize: "0.85rem", fontWeight: 600, color: "#cbd5e1", marginBottom: 8 }}>
              {w.step1.objectiveLabel}
            </label>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
              <button
                type="button"
                onClick={() => setDirectionality("vendor_to_clients")}
                style={{
                  padding: "14px 16px",
                  borderRadius: 12,
                  border: directionality === "vendor_to_clients" ? "2px solid #0284c7" : "1px solid #334155",
                  background: directionality === "vendor_to_clients" ? "rgba(2, 132, 199, 0.15)" : "#1e293b",
                  color: "#f8fafc",
                  textAlign: "left",
                  cursor: "pointer",
                  display: "flex",
                  alignItems: "center",
                  gap: 12,
                }}
              >
                <Briefcase style={{ width: 22, height: 22, color: "#38bdf8", flexShrink: 0 }} />
                <div>
                  <div style={{ fontWeight: 600, fontSize: "0.95rem" }}>{w.step1.vendorTitle}</div>
                  <div style={{ fontSize: "0.75rem", color: "#94a3b8" }}>{w.step1.vendorDesc}</div>
                </div>
              </button>

              <button
                type="button"
                onClick={() => setDirectionality("client_to_vendors")}
                style={{
                  padding: "14px 16px",
                  borderRadius: 12,
                  border: directionality === "client_to_vendors" ? "2px solid #10b981" : "1px solid #334155",
                  background: directionality === "client_to_vendors" ? "rgba(16, 185, 129, 0.15)" : "#1e293b",
                  color: "#f8fafc",
                  textAlign: "left",
                  cursor: "pointer",
                  display: "flex",
                  alignItems: "center",
                  gap: 12,
                }}
              >
                <ShoppingBag style={{ width: 22, height: 22, color: "#34d399", flexShrink: 0 }} />
                <div>
                  <div style={{ fontWeight: 600, fontSize: "0.95rem" }}>{w.step1.buyerTitle}</div>
                  <div style={{ fontSize: "0.75rem", color: "#94a3b8" }}>{w.step1.buyerDesc}</div>
                </div>
              </button>
            </div>
          </div>

          {/* Natural Search Mode */}
          <div style={{ marginBottom: 24 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
              <label style={{ fontSize: "0.85rem", fontWeight: 600, color: "#cbd5e1" }}>
                {w.step1.briefLabel}
              </label>
              <button
                type="button"
                onClick={() => setSearchMode(searchMode === "natural" ? "guided" : "natural")}
                style={{ background: "none", border: "none", color: "#38bdf8", fontSize: "0.78rem", cursor: "pointer", textDecoration: "underline" }}
              >
                {searchMode === "natural" ? w.step1.switchToGuided : w.step1.switchToNatural}
              </button>
            </div>

            {searchMode === "natural" ? (
              <>
                <textarea
                  rows={3}
                  value={naturalBrief}
                  onChange={(e) => {
                    const val = e.target.value;
                    setNaturalBrief(val);
                    if (step1Error) setStep1Error(null);
                    const vLower = val.toLowerCase();
                    if (/\b(?:proveedor|que\s+(?:vendan|hagan|distribuyan|suministren|presten)|donde\s+comprar|cotizar|comprar)\b/i.test(vLower) && !/\bclientes?\b/i.test(vLower)) {
                      setDirectionality("client_to_vendors");
                    }
                  }}
                  placeholder={w.step1.briefPlaceholder}
                  style={{
                    width: "100%",
                    padding: "12px 16px",
                    borderRadius: 12,
                    background: "#020617",
                    border: step1Error ? "1px solid #f43f5e" : "1px solid #334155",
                    color: "#f8fafc",
                    fontSize: "0.95rem",
                    resize: "vertical",
                  }}
                />
                {step1Error && (
                  <span style={{ fontSize: "0.75rem", color: "#f43f5e", marginTop: 4, display: "block" }}>
                    {step1Error}
                  </span>
                )}

                {/* Assigned Coverage Badge (When resolved & confirmed) */}
                {selectedCountry && selectedCity && (
                  <div
                    style={{
                      marginTop: 10,
                      padding: "8px 12px",
                      borderRadius: 8,
                      background: "rgba(16, 185, 129, 0.08)",
                      border: "1px solid rgba(16, 185, 129, 0.25)",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: 8,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <MapPin style={{ width: 15, height: 15, color: "#34d399", flexShrink: 0 }} />
                      <span style={{ fontSize: "0.8rem", color: "#e2e8f0" }}>
                        <strong>{isEn ? "Assigned Coverage:" : "Cobertura Asignada:"}</strong>{" "}
                        {selectedCity}{" "}
                        {selectedCountry === "CO" ? "🇨🇴" : selectedCountry === "DO" ? "🇩🇴" : selectedCountry === "EC" ? "🇪🇨" : ""}
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        setSelectedCountry("");
                        setSelectedCity("");
                        setExplicitGeoConfirmed(false);
                      }}
                      style={{
                        background: "none",
                        border: "none",
                        color: "#94a3b8",
                        fontSize: "0.75rem",
                        cursor: "pointer",
                        textDecoration: "underline",
                        padding: 0,
                      }}
                    >
                      {isEn ? "Change location" : "Cambiar ubicación"}
                    </button>
                  </div>
                )}

                {/* Geographic Disambiguation & Homonym Resolution Card */}
                {(!selectedCountry || !selectedCity || detectedGeo.isAmbiguous) && naturalBrief.trim().length >= 4 && (
                  <div
                    style={{
                      marginTop: 12,
                      padding: "12px 14px",
                      borderRadius: 10,
                      background: detectedGeo.isUnsupported ? "rgba(239, 68, 68, 0.08)" : "rgba(245, 158, 11, 0.08)",
                      border: detectedGeo.isUnsupported ? "1px solid rgba(239, 68, 68, 0.3)" : "1px solid rgba(245, 158, 11, 0.3)",
                    }}
                  >
                    {detectedGeo.isUnsupported ? (
                      <>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                          <AlertCircle style={{ width: 16, height: 16, color: "#f87171", flexShrink: 0 }} />
                          <span style={{ fontSize: "0.82rem", fontWeight: 600, color: "#fca5a5" }}>
                            {isEn
                              ? `Coverage for ${detectedGeo.unsupportedName || "this market"} is in development`
                              : `Cobertura para ${detectedGeo.unsupportedName || "este mercado"} en fase de integración`}
                          </span>
                        </div>
                        <p style={{ fontSize: "0.75rem", color: "#cbd5e1", margin: "0 0 10px 0" }}>
                          {isEn
                            ? "Michito currently operates with certified live access to official commercial registries in Colombia 🇨🇴, Dominican Republic 🇩🇴, and Ecuador 🇪🇨. Please select an available market below:"
                            : "Michito opera actualmente con conexión certificada en vivo a los registros oficiales de Colombia 🇨🇴, República Dominicana 🇩🇴 y Ecuador 🇪🇨. Selecciona uno de nuestros mercados disponibles:"}
                        </p>
                      </>
                    ) : detectedGeo.isHomonym === "santiago" ? (
                      <>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                          <MapPin style={{ width: 16, height: 16, color: "#f59e0b", flexShrink: 0 }} />
                          <span style={{ fontSize: "0.82rem", fontWeight: 600, color: "#fef3c7" }}>
                            {isEn ? "Which 'Santiago' should we audit?" : "¿A cuál 'Santiago' te refieres en tu búsqueda?"}
                          </span>
                        </div>
                        <p style={{ fontSize: "0.75rem", color: "#d1d5db", margin: "0 0 10px 0" }}>
                          {isEn
                            ? "We detected 'Santiago' in your brief. Please confirm your target city among our active official registries:"
                            : "Detectamos 'Santiago' en tu requerimiento. Por favor confirma la ciudad objetivo entre nuestros registros oficiales:"}
                        </p>
                      </>
                    ) : (
                      <>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                          <MapPin style={{ width: 16, height: 16, color: "#f59e0b", flexShrink: 0 }} />
                          <span style={{ fontSize: "0.82rem", fontWeight: 600, color: "#fef3c7" }}>
                            {isEn ? "Which country / jurisdiction should we audit?" : "¿En qué país o jurisdicción buscas prospectos?"}
                          </span>
                        </div>
                        <p style={{ fontSize: "0.75rem", color: "#d1d5db", margin: "0 0 10px 0" }}>
                          {isEn
                            ? "Select your target market so we query the official commercial registry and verify real active companies:"
                            : "Selecciona el mercado objetivo para auditar el registro mercantil correspondiente y certificar empresas activas:"}
                        </p>
                      </>
                    )}

                    <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                      {detectedGeo.isHomonym === "santiago" ? (
                        <>
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedCountry("DO");
                              setSelectedCity("Santiago de los Caballeros");
                              setExplicitGeoConfirmed(true);
                              if (step1Error) setStep1Error(null);
                            }}
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 6,
                              padding: "6px 12px",
                              borderRadius: 8,
                              background: selectedCountry === "DO" && selectedCity.includes("Santiago") ? "rgba(56, 189, 248, 0.2)" : "#1e293b",
                              border: selectedCountry === "DO" && selectedCity.includes("Santiago") ? "1px solid #38bdf8" : "1px solid #334155",
                              color: "#f8fafc",
                              fontSize: "0.8rem",
                              cursor: "pointer",
                              fontWeight: 500,
                            }}
                          >
                            <span>🇩🇴 Santiago de los Caballeros</span>
                            <span style={{ fontSize: "0.7rem", color: "#94a3b8" }}>(Rep. Dominicana)</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedCountry("CO");
                              setSelectedCity("Cali");
                              setExplicitGeoConfirmed(true);
                              if (step1Error) setStep1Error(null);
                            }}
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 6,
                              padding: "6px 12px",
                              borderRadius: 8,
                              background: selectedCountry === "CO" && selectedCity === "Cali" ? "rgba(56, 189, 248, 0.2)" : "#1e293b",
                              border: selectedCountry === "CO" && selectedCity === "Cali" ? "1px solid #38bdf8" : "1px solid #334155",
                              color: "#f8fafc",
                              fontSize: "0.8rem",
                              cursor: "pointer",
                              fontWeight: 500,
                            }}
                          >
                            <span>🇨🇴 Santiago de Cali</span>
                            <span style={{ fontSize: "0.7rem", color: "#94a3b8" }}>(Colombia)</span>
                          </button>
                          <div
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 6,
                              padding: "6px 12px",
                              borderRadius: 8,
                              background: "#0f172a",
                              border: "1px dashed #475569",
                              color: "#64748b",
                              fontSize: "0.8rem",
                              cursor: "not-allowed",
                            }}
                            title="Próximamente disponible"
                          >
                            <span>🇨🇱 Santiago de Chile</span>
                            <span style={{ fontSize: "0.7rem", color: "#64748b" }}>(Próximamente)</span>
                          </div>
                        </>
                      ) : (
                        <>
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedCountry("DO");
                              setSelectedCity(naturalBrief.toLowerCase().includes("santiago") ? "Santiago de los Caballeros" : "Santo Domingo");
                              setExplicitGeoConfirmed(true);
                              if (step1Error) setStep1Error(null);
                            }}
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 6,
                              padding: "6px 12px",
                              borderRadius: 8,
                              background: selectedCountry === "DO" ? "rgba(56, 189, 248, 0.2)" : "#1e293b",
                              border: selectedCountry === "DO" ? "1px solid #38bdf8" : "1px solid #334155",
                              color: "#f8fafc",
                              fontSize: "0.8rem",
                              cursor: "pointer",
                              fontWeight: 500,
                            }}
                          >
                            <span>🇩🇴 República Dominicana</span>
                            <span style={{ fontSize: "0.7rem", color: "#94a3b8" }}>(Santo Domingo)</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedCountry("CO");
                              const bLow = naturalBrief.toLowerCase();
                              const city = bLow.includes("medellin") || bLow.includes("medellín") || bLow.includes("poblado") ? "Medellín" : "Bogotá";
                              setSelectedCity(city);
                              setExplicitGeoConfirmed(true);
                              if (step1Error) setStep1Error(null);
                            }}
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 6,
                              padding: "6px 12px",
                              borderRadius: 8,
                              background: selectedCountry === "CO" ? "rgba(56, 189, 248, 0.2)" : "#1e293b",
                              border: selectedCountry === "CO" ? "1px solid #38bdf8" : "1px solid #334155",
                              color: "#f8fafc",
                              fontSize: "0.8rem",
                              cursor: "pointer",
                              fontWeight: 500,
                            }}
                          >
                            <span>🇨🇴 Colombia</span>
                            <span style={{ fontSize: "0.7rem", color: "#94a3b8" }}>(Medellín / Bogotá)</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedCountry("EC");
                              const bLow = naturalBrief.toLowerCase();
                              const city = bLow.includes("guayaquil") ? "Guayaquil" : "Quito";
                              setSelectedCity(city);
                              setExplicitGeoConfirmed(true);
                              if (step1Error) setStep1Error(null);
                            }}
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 6,
                              padding: "6px 12px",
                              borderRadius: 8,
                              background: selectedCountry === "EC" ? "rgba(56, 189, 248, 0.2)" : "#1e293b",
                              border: selectedCountry === "EC" ? "1px solid #38bdf8" : "1px solid #334155",
                              color: "#f8fafc",
                              fontSize: "0.8rem",
                              cursor: "pointer",
                              fontWeight: 500,
                            }}
                          >
                            <span>🇪🇨 Ecuador</span>
                            <span style={{ fontSize: "0.7rem", color: "#94a3b8" }}>(Quito / Guayaquil)</span>
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                )}

                {/* Intent Ambiguity Disambiguation Card */}
                {isAmbiguousIntent && (
                  <div
                    style={{
                      marginTop: 12,
                      padding: "12px 14px",
                      borderRadius: 10,
                      background: "rgba(56, 189, 248, 0.08)",
                      border: "1px solid rgba(56, 189, 248, 0.3)",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                      <HelpCircle style={{ width: 16, height: 16, color: "#38bdf8", flexShrink: 0 }} />
                      <span style={{ fontSize: "0.8rem", fontWeight: 600, color: "#e2e8f0" }}>
                        Tu búsqueda menciona clientes y proveedores a la vez: ¿Cuál es tu objetivo?
                      </span>
                    </div>
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                      <label
                        onClick={() => setDirectionality("client_to_vendors")}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          padding: "8px 12px",
                          borderRadius: 8,
                          cursor: "pointer",
                          background: directionality === "client_to_vendors" ? "rgba(16, 185, 129, 0.2)" : "#0f172a",
                          border: directionality === "client_to_vendors" ? "1px solid #10b981" : "1px solid #334155",
                          fontSize: "0.78rem",
                          color: "#f8fafc",
                        }}
                      >
                        <input
                          type="radio"
                          name="intent_directionality"
                          checked={directionality === "client_to_vendors"}
                          onChange={() => setDirectionality("client_to_vendors")}
                          style={{ accentColor: "#10b981" }}
                        />
                        <span><strong>Busco Proveedores</strong> (Quiero comprarles / cotizarles)</span>
                      </label>
                      <label
                        onClick={() => setDirectionality("vendor_to_clients")}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          padding: "8px 12px",
                          borderRadius: 8,
                          cursor: "pointer",
                          background: directionality === "vendor_to_clients" ? "rgba(56, 189, 248, 0.2)" : "#0f172a",
                          border: directionality === "vendor_to_clients" ? "1px solid #38bdf8" : "1px solid #334155",
                          fontSize: "0.78rem",
                          color: "#f8fafc",
                        }}
                      >
                        <input
                          type="radio"
                          name="intent_directionality"
                          checked={directionality === "vendor_to_clients"}
                          onChange={() => setDirectionality("vendor_to_clients")}
                          style={{ accentColor: "#38bdf8" }}
                        />
                        <span><strong>Busco Clientes</strong> (Quiero venderles mis productos)</span>
                      </label>
                    </div>
                  </div>
                )}

                {/* Quick suggestions */}
                <div style={{ marginTop: 12 }}>
                  <span style={{ fontSize: "0.75rem", color: "#64748b", display: "block", marginBottom: 6 }}>
                    {w.step1.popularExamples}
                  </span>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
                    {suggestionPills.map((p, idx) => (
                      <button
                        key={idx}
                        type="button"
                        onClick={() => {
                          setNaturalBrief(p.text);
                          setSelectedCountry(p.country);
                          setSelectedCity(p.city);
                          if (step1Error) setStep1Error(null);
                        }}
                        style={{
                          background: "#1e293b",
                          border: "1px solid #334155",
                          borderRadius: 20,
                          padding: "4px 12px",
                          color: "#cbd5e1",
                          fontSize: "0.75rem",
                          cursor: "pointer",
                          transition: "all 0.15s ease",
                        }}
                      >
                        {p.label}
                      </button>
                    ))}
                  </div>
                </div>
              </>
            ) : (
              /* Guided Dropdowns */
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 12 }}>
                <div>
                  <label style={{ fontSize: "0.75rem", color: "#94a3b8", display: "block", marginBottom: 4 }}>{w.step1.countryLabel}</label>
                  <select
                    value={selectedCountry}
                    onChange={(e) => {
                      const c = e.target.value;
                      setSelectedCountry(c);
                      setSelectedCity((countryCities[c] || [])[0] || "");
                      setExplicitGeoConfirmed(true);
                      if (step1Error) setStep1Error(null);
                    }}
                    style={{ width: "100%", padding: "10px", borderRadius: 8, background: "#020617", color: "#fff", border: "1px solid #334155" }}
                  >
                    {!selectedCountry && <option value="" disabled>{isEn ? "Select Country..." : "Selecciona un país..."}</option>}
                    {Object.values(SUPPORTED_COUNTRIES).filter((c) => countryCities[c.code]).map((c) => (
                      <option key={c.code} value={c.code}>{c.name} {c.flag}</option>
                    ))}
                  </select>
                </div>

                <div>
                  <label style={{ fontSize: "0.75rem", color: "#94a3b8", display: "block", marginBottom: 4 }}>{w.step1.cityLabel}</label>
                  <select
                    value={selectedCity}
                    onChange={(e) => {
                      setSelectedCity(e.target.value);
                      setExplicitGeoConfirmed(true);
                      if (step1Error) setStep1Error(null);
                    }}
                    style={{ width: "100%", padding: "10px", borderRadius: 8, background: "#020617", color: "#fff", border: "1px solid #334155" }}
                  >
                    {!selectedCity && <option value="" disabled>{isEn ? "Select City..." : "Selecciona una ciudad..."}</option>}
                    {(countryCities[selectedCountry] || []).map((ct) => (
                      <option key={ct} value={ct}>{ct}</option>
                    ))}
                  </select>
                </div>

                <div>
                  <label style={{ fontSize: "0.75rem", color: "#94a3b8", display: "block", marginBottom: 4 }}>{w.step1.sectorLabel}</label>
                  <select
                    value={selectedSectorName}
                    onChange={(e) => setSelectedSectorName(e.target.value)}
                    style={{ width: "100%", padding: "10px", borderRadius: 8, background: "#020617", color: "#fff", border: "1px solid #334155" }}
                  >
                    {industriesList.map((ind) => (
                      <option key={ind.ciiu} value={ind.name}>{ind.name}</option>
                    ))}
                  </select>
                </div>
              </div>
            )}
          </div>

          {/* Reassuring Radar Banner */}
          <div style={{ background: "rgba(56, 189, 248, 0.1)", border: "1px solid rgba(56, 189, 248, 0.25)", borderRadius: 12, padding: "12px 16px", marginBottom: 28, display: "flex", alignItems: "center", gap: 12 }}>
            <Sparkles style={{ width: 20, height: 20, color: "#38bdf8", flexShrink: 0 }} />
            <div style={{ fontSize: "0.825rem", color: "#e2e8f0" }}>
              <strong>{w.step1.auditBannerBold}</strong>{" "}
              {w.step1.auditBannerTemplate.replace(
                "{country}",
                selectedCountry === "DO"
                  ? w.step1.countryNames.DO
                  : selectedCountry === "EC"
                  ? w.step1.countryNames.EC
                  : w.step1.countryNames.CO
              )}
            </div>
          </div>

          {/* Navigation Buttons */}
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            {onBack ? (
              <button
                type="button"
                onClick={onBack}
                style={{ background: "none", border: "none", color: "#94a3b8", cursor: "pointer", display: "flex", alignItems: "center", gap: 6, fontSize: "0.875rem" }}
              >
                <ArrowLeft style={{ width: 16, height: 16 }} />
                <span>{w.step1.backToHome}</span>
              </button>
            ) : <div />}

            <button
              type="button"
              disabled={isProbingDepth}
              onClick={handleProceedFromStep1}
              style={{
                background: isProbingDepth ? "#334155" : "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)",
                border: "none",
                borderRadius: 12,
                padding: "12px 24px",
                color: "#ffffff",
                fontWeight: 600,
                fontSize: "0.95rem",
                cursor: isProbingDepth ? "wait" : "pointer",
                display: "flex",
                alignItems: "center",
                gap: 8,
                opacity: isProbingDepth ? 0.8 : 1,
              }}
            >
              {isProbingDepth ? (
                <>
                  <Loader2 className="animate-spin" style={{ width: 18, height: 18 }} />
                  <span>Consultando universo real en vivo...</span>
                </>
              ) : (
                <>
                  <span>{w.step1.continueBtn}</span>
                  <ArrowRight style={{ width: 18, height: 18 }} />
                </>
              )}
            </button>
          </div>
        </div>
      )}

      {/* STEP 2: VOLUME & TIER */}
      {currentStep === 2 && (
        <div className="wizard-card" style={{ background: "#0f172a", border: "1px solid #1e293b", borderRadius: 16, padding: "32px 24px" }}>
          <div style={{ marginBottom: 20 }}>
            <span style={{ fontSize: "0.75rem", textTransform: "uppercase", letterSpacing: 1, color: "#38bdf8", fontWeight: 700 }}>
              {w.step2.kicker}
            </span>
            <h2 style={{ fontSize: "1.5rem", fontWeight: 700, color: "#f8fafc", marginTop: 4, marginBottom: 8 }}>
              {w.step2.title}
            </h2>
            <p style={{ color: "#94a3b8", fontSize: "0.9rem" }}>
              {w.step2.subtitle}
            </p>
          </div>

          {/* Real-time Universe Market Sample Size Card */}
          {probeResult && (
            <div
              style={{
                marginBottom: 24,
                padding: "16px 20px",
                borderRadius: 14,
                background: probeResult.is_sample_limited
                  ? "rgba(245, 158, 11, 0.08)"
                  : "rgba(16, 185, 129, 0.08)",
                border: probeResult.is_sample_limited
                  ? "1px solid rgba(245, 158, 11, 0.35)"
                  : "1px solid rgba(16, 185, 129, 0.35)",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", flexWrap: "wrap", gap: 12 }}>
                <div style={{ maxWidth: 540 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                    <Sparkles style={{ width: 18, height: 18, color: probeResult.is_sample_limited ? "#f59e0b" : "#10b981", flexShrink: 0 }} />
                    <span style={{ fontWeight: 700, fontSize: "0.95rem", color: "#f8fafc" }}>
                      Universo Real Detectado en Registros Oficiales
                    </span>
                    <span style={{ fontSize: "0.72rem", padding: "2px 8px", borderRadius: 12, background: "#1e293b", color: "#94a3b8", border: "1px solid #334155" }}>
                      {probeResult.target_city}
                    </span>
                  </div>
                  <p style={{ fontSize: "0.85rem", color: "#cbd5e1", margin: "4px 0 0 0", lineHeight: 1.4 }}>
                    {probeResult.advice_message}
                  </p>
                  {probeResult.business_understanding && (
                    <div style={{ marginTop: 8, padding: "8px 12px", borderRadius: 8, background: "rgba(56, 189, 248, 0.08)", border: "1px solid rgba(56, 189, 248, 0.25)", fontSize: "0.8rem", color: "#e2e8f0", lineHeight: 1.4 }}>
                      <strong style={{ color: "#38bdf8" }}>Perfil B2B detectado:</strong> {probeResult.business_understanding}
                    </div>
                  )}
                  {probeResult.ciiu_codes && probeResult.ciiu_codes.length > 0 && (
                    <div style={{ display: "flex", gap: 6, marginTop: 8, flexWrap: "wrap", alignItems: "center" }}>
                      <span style={{ fontSize: "0.72rem", color: "#64748b" }}>CIIU vinculados:</span>
                      {probeResult.ciiu_codes.map((c) => (
                        <span key={c} style={{ fontSize: "0.72rem", padding: "1px 6px", borderRadius: 4, background: "#1e293b", color: "#38bdf8", border: "1px solid #334155" }}>
                          CIIU {c}
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
                  <div style={{ textAlign: "right" }}>
                    <div style={{ fontSize: "0.72rem", color: "#94a3b8" }}>Empresas en {probeResult.target_city}</div>
                    <div style={{ fontSize: "1.35rem", fontWeight: 800, color: probeResult.is_sample_limited ? "#f59e0b" : "#10b981" }}>
                      ~{probeResult.sample_size.toLocaleString()}
                    </div>
                  </div>
                  {probeResult.national_sample_size > probeResult.sample_size && (
                    <div style={{ textAlign: "right", borderLeft: "1px solid #334155", paddingLeft: 16 }}>
                      <div style={{ fontSize: "0.72rem", color: "#94a3b8" }}>Universo Nacional 🇨🇴</div>
                      <div style={{ fontSize: "1.35rem", fontWeight: 800, color: "#38bdf8" }}>
                        ~{probeResult.national_sample_size.toLocaleString()}
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {probeResult.is_sample_limited && !selectedCity.toLowerCase().includes("nacional") && (
                <div style={{ marginTop: 12, paddingTop: 12, borderTop: "1px solid rgba(245, 158, 11, 0.2)", display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                  <span style={{ fontSize: "0.8rem", color: "#fcd34d" }}>
                    Para obtener 250, 500 o 1.000 leads en este nicho específico sin perder calidad, amplía a cobertura nacional.
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      const natCity = selectedCountry === "CO"
                        ? "Cobertura Nacional (Colombia)"
                        : selectedCountry === "EC"
                        ? "Cobertura Nacional (Ecuador)"
                        : "Cobertura Nacional (República Dominicana)";
                      setSelectedCity(natCity);
                      setGeoScope("national");
                      dispatch(selectCity(natCity));
                      if (probeResult) {
                        setProbeResult({
                          ...probeResult,
                          target_city: natCity,
                          sample_size: probeResult.national_sample_size,
                          is_sample_limited: false,
                          recommended_max: 1000,
                          advice_message: `Cobertura Nacional activada. Universo de ~${probeResult.national_sample_size.toLocaleString()} empresas disponible.`
                        });
                      }
                    }}
                    style={{
                      background: "#f59e0b",
                      color: "#0f172a",
                      fontWeight: 700,
                      fontSize: "0.78rem",
                      padding: "6px 14px",
                      borderRadius: 8,
                      border: "none",
                      cursor: "pointer",
                      display: "flex",
                      alignItems: "center",
                      gap: 6,
                    }}
                  >
                    <span>Ampliar a Cobertura Nacional 🇨🇴</span>
                  </button>
                </div>
              )}
            </div>
          )}

          {/* Volume Cards */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(130px, 1fr))", gap: 12, marginBottom: 28 }}>
            {[
              { vol: 50, label: `50 ${w.step2.accounts}`, badge: w.step2.volumes.v50.badge, sub: w.step2.volumes.v50.sub },
              { vol: 100, label: `100 ${w.step2.accounts}`, badge: w.step2.volumes.v100.badge, sub: w.step2.volumes.v100.sub },
              { vol: 250, label: `250 ${w.step2.accounts}`, badge: w.step2.volumes.v250.badge, sub: w.step2.volumes.v250.sub },
              { vol: 500, label: `500 ${w.step2.accounts}`, badge: w.step2.volumes.v500.badge, sub: w.step2.volumes.v500.sub },
              { vol: 1000, label: `${isEn ? "1,000" : "1.000"} ${w.step2.accounts}`, badge: w.step2.volumes.v1000.badge, sub: w.step2.volumes.v1000.sub },
            ].map((v) => {
              const isNationalSelected = selectedCity.toLowerCase().includes("nacional") || geoScope === "national";
              const isExceeded = Boolean(!isNationalSelected && probeResult?.is_sample_limited && v.vol > (probeResult.recommended_max || 100));

              return (
                <button
                  key={v.vol}
                  type="button"
                  disabled={isExceeded}
                  onClick={() => {
                    if (!isExceeded) setSelectedVolume(v.vol);
                  }}
                  style={{
                    padding: "16px 12px",
                    borderRadius: 12,
                    border: selectedVolume === v.vol ? "2px solid #38bdf8" : "1px solid #334155",
                    background: selectedVolume === v.vol ? "rgba(56, 189, 248, 0.15)" : "#1e293b",
                    color: "#f8fafc",
                    cursor: isExceeded ? "not-allowed" : "pointer",
                    textAlign: "center",
                    opacity: isExceeded ? 0.45 : 1,
                    position: "relative",
                  }}
                >
                  <div style={{ fontWeight: 700, fontSize: "1.1rem", color: selectedVolume === v.vol ? "#38bdf8" : "#f8fafc" }}>
                    {v.label}
                  </div>
                  {isExceeded ? (
                    <div style={{ fontSize: "0.68rem", color: "#f59e0b", fontWeight: 700, marginTop: 4 }}>
                      Requiere Nacional
                    </div>
                  ) : (
                    <div style={{ fontSize: "0.7rem", color: "#10b981", fontWeight: 700, marginTop: 4 }}>
                      {v.badge}
                    </div>
                  )}
                  <div style={{ fontSize: "0.75rem", color: "#94a3b8", marginTop: 4 }}>
                    {v.sub}
                  </div>
                </button>
              );
            })}
          </div>

          {/* Tier Selection */}
          <div style={{ marginBottom: 28 }}>
            <label style={{ display: "block", fontSize: "0.85rem", fontWeight: 600, color: "#cbd5e1", marginBottom: 12 }}>
              {w.step2.tierLabel}
            </label>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 12 }}>
              {[
                { tier: 1, title: w.step2.tiers.t1.title, desc: w.step2.tiers.t1.desc, rate: w.step2.tiers.t1.rate },
                { tier: 2, title: w.step2.tiers.t2.title, desc: w.step2.tiers.t2.desc, rate: w.step2.tiers.t2.rate },
                { tier: 3, title: w.step2.tiers.t3.title, desc: w.step2.tiers.t3.desc, rate: w.step2.tiers.t3.rate },
              ].map((t) => (
                <button
                  key={t.tier}
                  type="button"
                  onClick={() => setSelectedTier(t.tier)}
                  style={{
                    padding: "16px",
                    borderRadius: 12,
                    border: selectedTier === t.tier ? "2px solid #0284c7" : "1px solid #334155",
                    background: selectedTier === t.tier ? "rgba(2, 132, 199, 0.15)" : "#1e293b",
                    color: "#f8fafc",
                    textAlign: "left",
                    cursor: "pointer",
                  }}
                >
                  <div style={{ fontWeight: 600, fontSize: "0.95rem", color: selectedTier === t.tier ? "#38bdf8" : "#f8fafc" }}>
                    {t.title}
                  </div>
                  <div style={{ fontSize: "0.78rem", color: "#94a3b8", marginTop: 6, lineHeight: 1.4 }}>
                    {t.desc}
                  </div>
                  <div style={{ fontSize: "0.825rem", color: "#38bdf8", fontWeight: 700, marginTop: 10 }}>
                    {w.step2.startingAt} {t.rate} {w.step2.perAccount}
                  </div>
                </button>
              ))}
            </div>
          </div>

          {/* Geographic Scope Preference */}
          <div style={{ marginBottom: 28 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
              <MapPin style={{ width: 16, height: 16, color: "#38bdf8" }} />
              <label style={{ fontSize: "0.85rem", fontWeight: 600, color: "#cbd5e1" }}>
                {(w.step2 as any).geoScopeLabel || "Preferencia de Cobertura Geográfica:"}
              </label>
            </div>
            <p style={{ fontSize: "0.78rem", color: "#94a3b8", marginBottom: 12 }}>
              {(w.step2 as any).geoScopeSub || "Elige cómo debe proceder Michito si tu nicho cuenta con un inventario verificado limitado en el municipio objetivo:"}
            </p>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 12 }}>
              {[
                {
                  id: "strict_city",
                  title: (w.step2 as any).geoScopes?.strict?.title || "Municipio Estricto",
                  desc: (w.step2 as any).geoScopes?.strict?.desc || "Limitado al perímetro municipal. Se detiene si el inventario local es menor al lote.",
                  badge: (w.step2 as any).geoScopes?.strict?.badge || "Perímetro Municipal",
                },
                {
                  id: "metro_area",
                  title: (w.step2 as any).geoScopes?.metro?.title || "Valle Metropolitano",
                  desc: (w.step2 as any).geoScopes?.metro?.desc || "Incluye el municipio principal y ciudades contiguas del área metropolitana (hasta 25 km).",
                  badge: (w.step2 as any).geoScopes?.metro?.badge || "Recomendado para B2B",
                },
                {
                  id: "national",
                  title: (w.step2 as any).geoScopes?.national?.title || "Expansión Nacional",
                  desc: (w.step2 as any).geoScopes?.national?.desc || "Amplía a proveedores certificados en el departamento y a nivel nacional si se agota el inventario local.",
                  badge: (w.step2 as any).geoScopes?.national?.badge || "Máxima Cobertura",
                },
              ].map((s) => (
                <button
                  key={s.id}
                  type="button"
                  onClick={() => setGeoScope(s.id)}
                  style={{
                    padding: "14px",
                    borderRadius: 12,
                    border: geoScope === s.id ? "2px solid #0284c7" : "1px solid #334155",
                    background: geoScope === s.id ? "rgba(2, 132, 199, 0.15)" : "#1e293b",
                    color: "#f8fafc",
                    textAlign: "left",
                    cursor: "pointer",
                    display: "flex",
                    flexDirection: "column",
                    justifyContent: "space-between",
                  }}
                >
                  <div>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 6 }}>
                      <span style={{ fontWeight: 600, fontSize: "0.92rem", color: geoScope === s.id ? "#38bdf8" : "#f8fafc" }}>
                        {s.title}
                      </span>
                      {geoScope === s.id && (
                        <Check style={{ width: 14, height: 14, color: "#38bdf8" }} />
                      )}
                    </div>
                    <div style={{ fontSize: "0.75rem", color: "#94a3b8", lineHeight: 1.4 }}>
                      {s.desc}
                    </div>
                  </div>
                  <div style={{ marginTop: 10 }}>
                    <span
                      style={{
                        fontSize: "0.68rem",
                        padding: "2px 8px",
                        borderRadius: 10,
                        background: s.id === "metro_area" ? "rgba(16, 185, 129, 0.15)" : "#0f172a",
                        color: s.id === "metro_area" ? "#10b981" : "#94a3b8",
                        border: s.id === "metro_area" ? "1px solid rgba(16, 185, 129, 0.3)" : "1px solid #334155",
                        fontWeight: 600,
                      }}
                    >
                      {s.badge}
                    </span>
                  </div>
                </button>
              ))}
            </div>
          </div>

          {/* Collapsible Advanced Filters */}
          <div style={{ marginBottom: 28, background: "#020617", borderRadius: 12, border: "1px solid #334155" }}>
            <button
              type="button"
              onClick={() => setShowAdvancedFilters(!showAdvancedFilters)}
              style={{
                width: "100%",
                padding: "14px 16px",
                background: "none",
                border: "none",
                color: "#cbd5e1",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                cursor: "pointer",
                fontSize: "0.875rem",
                fontWeight: 600,
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <Sliders style={{ width: 16, height: 16, color: "#38bdf8" }} />
                <span>{w.step2.advancedFiltersToggle}</span>
              </div>
              {showAdvancedFilters ? <ChevronUp style={{ width: 18, height: 18 }} /> : <ChevronDown style={{ width: 18, height: 18 }} />}
            </button>

            {showAdvancedFilters && (
              <div style={{ padding: "0 16px 16px 16px", borderTop: "1px solid #1e293b", marginTop: 8 }}>
                <div style={{ marginBottom: 12, paddingTop: 12 }}>
                  <label style={{ fontSize: "0.78rem", color: "#94a3b8", display: "block", marginBottom: 4 }}>
                    {w.step2.targetRolesLabel}
                  </label>
                  <input
                    type="text"
                    value={targetRolesText}
                    onChange={(e) => setTargetRolesText(e.target.value)}
                    style={{ width: "100%", padding: "8px 12px", borderRadius: 8, background: "#0f172a", border: "1px solid #334155", color: "#fff", fontSize: "0.85rem" }}
                  />
                </div>

                <div>
                  <label style={{ fontSize: "0.78rem", color: "#94a3b8", display: "block", marginBottom: 4 }}>
                    {w.step2.exclusionsLabel}
                  </label>
                  <input
                    type="text"
                    value={negativeExclusionsText}
                    onChange={(e) => setNegativeExclusionsText(e.target.value)}
                    placeholder={w.step2.exclusionsPlaceholder}
                    style={{ width: "100%", padding: "8px 12px", borderRadius: 8, background: "#0f172a", border: "1px solid #334155", color: "#fff", fontSize: "0.85rem" }}
                  />
                </div>
              </div>
            )}
          </div>

          {/* Pricing Recap Pill */}
          <div style={{ background: "rgba(16, 185, 129, 0.1)", border: "1px solid rgba(16, 185, 129, 0.25)", borderRadius: 12, padding: "14px 18px", marginBottom: 28, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <div>
              <div style={{ fontSize: "0.8rem", color: "#94a3b8" }}>{w.step2.recapTitle}</div>
              <div style={{ fontSize: "1.2rem", fontWeight: 700, color: "#10b981" }}>
                ${estimatedSubtotalCop.toLocaleString(isEn ? "en-US" : "es-CO")} COP{" "}
                <span style={{ fontSize: "0.8rem", fontWeight: 400, color: "#94a3b8" }}>
                  ({discountPct}% {w.step2.discountApplied})
                </span>
              </div>
            </div>
            <div style={{ textAlign: "right", fontSize: "0.75rem", color: "#64748b" }}>
              {w.step2.recapNote}
            </div>
          </div>

          {/* Navigation Buttons */}
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <button
              type="button"
              onClick={() => setCurrentStep(1)}
              style={{ background: "none", border: "none", color: "#94a3b8", cursor: "pointer", display: "flex", alignItems: "center", gap: 6, fontSize: "0.875rem" }}
            >
              <ArrowLeft style={{ width: 16, height: 16 }} />
              <span>{w.step2.back}</span>
            </button>

            <button
              type="button"
              onClick={() => setCurrentStep(3)}
              style={{
                background: "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)",
                border: "none",
                borderRadius: 12,
                padding: "12px 24px",
                color: "#ffffff",
                fontWeight: 600,
                fontSize: "0.95rem",
                cursor: "pointer",
                display: "flex",
                alignItems: "center",
                gap: 8,
              }}
            >
              <span>{w.step2.continueBtn}</span>
              <ArrowRight style={{ width: 18, height: 18 }} />
            </button>
          </div>
        </div>
      )}

      {/* STEP 3: CONTACT INFORMATION */}
      {currentStep === 3 && (
        <div className="wizard-card" style={{ background: "#0f172a", border: "1px solid #1e293b", borderRadius: 16, padding: "32px 24px" }}>
          <div style={{ marginBottom: 24 }}>
            <span style={{ fontSize: "0.75rem", textTransform: "uppercase", letterSpacing: 1, color: "#38bdf8", fontWeight: 700 }}>
              {w.step3.kicker}
            </span>
            <h2 style={{ fontSize: "1.5rem", fontWeight: 700, color: "#f8fafc", marginTop: 4, marginBottom: 8 }}>
              {w.step3.title}
            </h2>
            <p style={{ color: "#94a3b8", fontSize: "0.9rem" }}>
              {w.step3.subtitle}
            </p>
          </div>

          {submitError && (
            <div style={{ background: "rgba(225, 29, 72, 0.15)", border: "1px solid rgba(225, 29, 72, 0.4)", borderRadius: 12, padding: "14px 16px", marginBottom: 20, display: "flex", alignItems: "center", gap: 12 }}>
              <AlertCircle style={{ width: 20, height: 20, color: "#f43f5e", flexShrink: 0 }} />
              <div style={{ fontSize: "0.85rem", color: "#fda4af" }}>
                {submitError}
              </div>
            </div>
          )}

          {/* Contact Fields */}
          <div style={{ display: "flex", flexDirection: "column", gap: 16, marginBottom: 28 }}>
            <div>
              <label style={{ display: "block", fontSize: "0.85rem", fontWeight: 600, color: "#cbd5e1", marginBottom: 6 }}>
                {w.step3.nameLabel}
              </label>
              <div style={{ position: "relative" }}>
                <input
                  type="text"
                  value={buyerName}
                  onChange={(e) => {
                    setBuyerName(e.target.value);
                    if (clientErrors.name) setClientErrors({ ...clientErrors, name: undefined });
                  }}
                  placeholder={w.step3.namePlaceholder}
                  autoComplete="name"
                  style={{
                    width: "100%",
                    padding: "12px 16px 12px 40px",
                    borderRadius: 12,
                    background: "#020617",
                    border: clientErrors.name ? "1px solid #f43f5e" : "1px solid #334155",
                    color: "#f8fafc",
                    fontSize: "0.95rem",
                  }}
                />
                <User style={{ position: "absolute", left: 14, top: 14, width: 16, height: 16, color: "#64748b" }} />
              </div>
              {clientErrors.name && (
                <span style={{ fontSize: "0.75rem", color: "#f43f5e", marginTop: 4, display: "block" }}>{clientErrors.name}</span>
              )}
            </div>

            <div>
              <label style={{ display: "block", fontSize: "0.85rem", fontWeight: 600, color: "#cbd5e1", marginBottom: 6 }}>
                {w.step3.emailLabel}
              </label>
              <div style={{ position: "relative" }}>
                <input
                  type="email"
                  value={buyerEmail}
                  onChange={(e) => {
                    setBuyerEmail(e.target.value);
                    if (clientErrors.email) setClientErrors({ ...clientErrors, email: undefined });
                  }}
                  placeholder={w.step3.emailPlaceholder}
                  autoComplete="email"
                  style={{
                    width: "100%",
                    padding: "12px 16px 12px 40px",
                    borderRadius: 12,
                    background: "#020617",
                    border: clientErrors.email ? "1px solid #f43f5e" : "1px solid #334155",
                    color: "#f8fafc",
                    fontSize: "0.95rem",
                  }}
                />
                <Mail style={{ position: "absolute", left: 14, top: 14, width: 16, height: 16, color: "#64748b" }} />
              </div>
              {clientErrors.email && (
                <span style={{ fontSize: "0.75rem", color: "#f43f5e", marginTop: 4, display: "block" }}>{clientErrors.email}</span>
              )}
            </div>

            <div>
              <label style={{ display: "block", fontSize: "0.85rem", fontWeight: 600, color: "#cbd5e1", marginBottom: 6 }}>
                {w.step3.phoneLabel}
              </label>
              <div style={{ position: "relative" }}>
                <input
                  type="tel"
                  value={buyerPhone}
                  onChange={(e) => {
                    setBuyerPhone(e.target.value);
                    if (clientErrors.phone) setClientErrors({ ...clientErrors, phone: undefined });
                  }}
                  placeholder={w.step3.phonePlaceholder}
                  autoComplete="tel"
                  style={{
                    width: "100%",
                    padding: "12px 16px 12px 40px",
                    borderRadius: 12,
                    background: "#020617",
                    border: clientErrors.phone ? "1px solid #f43f5e" : "1px solid #334155",
                    color: "#f8fafc",
                    fontSize: "0.95rem",
                  }}
                />
                <Phone style={{ position: "absolute", left: 14, top: 14, width: 16, height: 16, color: "#64748b" }} />
              </div>
              {clientErrors.phone && (
                <span style={{ fontSize: "0.75rem", color: "#f43f5e", marginTop: 4, display: "block" }}>{clientErrors.phone}</span>
              )}
            </div>
          </div>

          {/* Navigation Buttons */}
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <button
              type="button"
              onClick={() => setCurrentStep(2)}
              disabled={isSubmitting}
              style={{ background: "none", border: "none", color: "#94a3b8", cursor: "pointer", display: "flex", alignItems: "center", gap: 6, fontSize: "0.875rem" }}
            >
              <ArrowLeft style={{ width: 16, height: 16 }} />
              <span>{w.step3.back}</span>
            </button>

            <button
              type="button"
              onClick={handleSubmitOrder}
              disabled={isSubmitting}
              style={{
                background: isSubmitting ? "#334155" : "linear-gradient(135deg, #10b981 0%, #059669 100%)",
                border: "none",
                borderRadius: 12,
                padding: "14px 28px",
                color: "#ffffff",
                fontWeight: 700,
                fontSize: "1rem",
                cursor: isSubmitting ? "not-allowed" : "pointer",
                display: "flex",
                alignItems: "center",
                gap: 10,
                boxShadow: "0 4px 14px rgba(16, 185, 129, 0.35)",
              }}
            >
              {isSubmitting ? (
                <>
                  <Loader2 style={{ width: 18, height: 18, animation: "spin 1s linear infinite" }} />
                  <span>{w.step3.submitting}</span>
                </>
              ) : (
                <>
                  <ShieldCheck style={{ width: 20, height: 20 }} />
                  <span>{w.step3.submitBtn}</span>
                </>
              )}
            </button>
          </div>
        </div>
      )}

      {/* STEP 4: SUCCESS & ASYNC HANDOFF CARD */}
      {currentStep === 4 && (
        <div className="wizard-card" style={{ background: "#0f172a", border: "1px solid #10b981", borderRadius: 16, padding: "40px 28px", textAlign: "center" }}>
          <div style={{ width: 64, height: 64, borderRadius: "50%", background: "rgba(16, 185, 129, 0.15)", border: "2px solid #10b981", display: "flex", alignItems: "center", justifyContent: "center", margin: "0 auto 20px auto" }}>
            <CheckCircle2 style={{ width: 36, height: 36, color: "#10b981" }} />
          </div>

          <span style={{ fontSize: "0.75rem", textTransform: "uppercase", letterSpacing: 1, color: "#10b981", fontWeight: 700 }}>
            {w.step4.badge}
          </span>
          <h2 style={{ fontSize: "1.75rem", fontWeight: 700, color: "#f8fafc", marginTop: 6, marginBottom: 12 }}>
            {w.step4.title}
          </h2>

          <div style={{ display: "inline-block", background: "#1e293b", padding: "6px 14px", borderRadius: 20, fontSize: "0.85rem", color: "#38bdf8", fontWeight: 600, marginBottom: 20 }}>
            {w.step4.orderPrefix}{submittedOrderId || w.step4.orderFallback}
          </div>

          <p style={{ color: "#cbd5e1", fontSize: "0.95rem", lineHeight: 1.6, maxWidth: 560, margin: "0 auto 28px auto" }}>
            {w.step4.descP1} <strong>{selectedCity}</strong> {w.step4.descP2}
            <br /><br />
            <strong>{w.step4.descP3}</strong> {w.step4.descP4} <strong>{buyerEmail}</strong> {w.step4.descP5}
          </p>

          {/* Action Buttons */}
          <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "center", gap: 12 }}>
            {submittedOrderId && onNavigateTrack && (
              <button
                type="button"
                onClick={() => onNavigateTrack(submittedOrderId)}
                style={{
                  background: "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)",
                  border: "none",
                  borderRadius: 12,
                  padding: "12px 22px",
                  color: "#ffffff",
                  fontWeight: 600,
                  fontSize: "0.9rem",
                  cursor: "pointer",
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                }}
              >
                <span>{w.step4.viewTracking}</span>
                <ExternalLink style={{ width: 16, height: 16 }} />
              </button>
            )}

            <button
              type="button"
              onClick={handleReset}
              style={{
                background: "#1e293b",
                border: "1px solid #334155",
                borderRadius: 12,
                padding: "12px 22px",
                color: "#e2e8f0",
                fontWeight: 600,
                fontSize: "0.9rem",
                cursor: "pointer",
                display: "flex",
                alignItems: "center",
                gap: 8,
              }}
            >
              <RotateCcw style={{ width: 16, height: 16 }} />
              <span>{w.step4.orderAnother}</span>
            </button>

            {onBack && (
              <button
                type="button"
                onClick={onBack}
                style={{
                  background: "none",
                  border: "1px solid #334155",
                  borderRadius: 12,
                  padding: "12px 22px",
                  color: "#94a3b8",
                  fontSize: "0.9rem",
                  cursor: "pointer",
                }}
              >
                {w.step4.backHome}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

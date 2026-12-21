import React, { useState, useEffect, useMemo } from "react";
import { useSelector } from "react-redux";
import { Save, RotateCcw, ShieldAlert, CheckCircle2 } from "lucide-react";
import { RootState } from "../../store";
import {
  useGetAdminSettingsQuery,
  useUpdateAdminSettingsMutation,
  AdminRuntimeSetting,
} from "../../store/api/michitoApi";

const CATEGORY_ORDER = [
  "sourcing",
  "places",
  "hitl",
  "relevance",
  "ai",
  "pricing",
  "enrichment",
  "enricher",
  "general",
];

function normalizeSettingsList(
  raw: Record<string, AdminRuntimeSetting> | AdminRuntimeSetting[] | undefined
): AdminRuntimeSetting[] {
  if (!raw) return [];
  if (Array.isArray(raw)) return raw;
  return Object.entries(raw).map(([k, v]) => ({
    ...v,
    key: v?.key || k,
  }));
}

function serializeForEditor(setting: AdminRuntimeSetting): any {
  if (setting.type === "json") {
    return typeof setting.value === "string"
      ? setting.value
      : JSON.stringify(setting.value ?? []);
  }
  return setting.value;
}

export const AdminSettingsTab: React.FC = () => {
  const { dict } = useSelector((state: RootState) => state.language);
  const { data, isLoading, error, refetch } = useGetAdminSettingsQuery();
  const [updateAdminSettings, { isLoading: isUpdating }] = useUpdateAdminSettingsMutation();

  const [initialSettings, setInitialSettings] = useState<Record<string, any>>({});
  const [localSettings, setLocalSettings] = useState<Record<string, any>>({});
  const [saveSuccess, setSaveSuccess] = useState(false);
  const [saveError, setSaveError] = useState("");

  const categoriesMap = (dict.admin?.categories || {}) as Record<string, string>;
  const descriptionsMap = (dict.admin?.settingDescriptions || {}) as Record<string, string>;

  const settingsList = useMemo(
    () => normalizeSettingsList(data?.settings),
    [data?.settings]
  );

  useEffect(() => {
    if (settingsList.length > 0) {
      const hydrated: Record<string, any> = {};
      settingsList.forEach((s) => {
        hydrated[s.key] = serializeForEditor(s);
      });
      setInitialSettings(hydrated);
      setLocalSettings(hydrated);
    }
  }, [settingsList]);

  const changedKeys = useMemo(() => {
    return Object.keys(localSettings).filter(
      (key) => localSettings[key] !== initialSettings[key]
    );
  }, [localSettings, initialSettings]);

  const hasChanges = changedKeys.length > 0;

  const handleChange = (key: string, value: any) => {
    setLocalSettings((prev) => ({ ...prev, [key]: value }));
    setSaveSuccess(false);
    setSaveError("");
  };

  const handleDiscard = () => {
    setLocalSettings(initialSettings);
    setSaveSuccess(false);
    setSaveError("");
  };

  const handleSave = async () => {
    try {
      setSaveError("");
      const payload: Record<string, any> = {};
      const keysToSubmit = hasChanges ? changedKeys : Object.keys(localSettings);

      for (const key of keysToSubmit) {
        const meta = settingsList.find((s) => s.key === key);
        const val = localSettings[key];
        if (meta?.type === "json") {
          try {
            payload[key] = typeof val === "string" ? JSON.parse(val) : val;
          } catch {
            setSaveError(
              `${dict.admin?.invalidJson || "Invalid JSON"} (${key})`
            );
            return;
          }
        } else {
          payload[key] = val;
        }
      }

      await updateAdminSettings(payload).unwrap();
      setInitialSettings(localSettings);
      setSaveSuccess(true);
      refetch();
    } catch (err: any) {
      setSaveError(err?.data?.detail || dict.admin?.saveError || "Failed to save settings.");
    }
  };

  if (isLoading) {
    return <div className="admin-loading">{dict.common?.loading || "Loading..."}</div>;
  }
  if (error) {
    return (
      <div className="admin-error" role="alert">
        {dict.admin?.fetchError || "Error loading settings."}
      </div>
    );
  }
  if (settingsList.length === 0) return null;

  // Group settings by canonical category key so labels stay reactive on language switch
  const groups: Record<string, { title: string; isKillSwitch: boolean; items: AdminRuntimeSetting[] }> = {};
  settingsList.forEach((s) => {
    const catKey = (s.category || "general").toLowerCase();
    const groupKey = s.group ? `custom:${s.group}` : catKey === "places" ? "sourcing" : catKey === "enricher" ? "enrichment" : catKey;
    if (!groups[groupKey]) {
      const title = s.group || categoriesMap[catKey] || categoriesMap[groupKey] || catKey;
      const isKillSwitch =
        groupKey === "sourcing" ||
        catKey === "places" ||
        title.toLowerCase().includes("kill-switch") ||
        title.toLowerCase().includes("interruptores");
      groups[groupKey] = { title, isKillSwitch, items: [] };
    }
    groups[groupKey].items.push(s);
  });

  const sortedGroupKeys = Object.keys(groups).sort((a, b) => {
    const idxA = CATEGORY_ORDER.indexOf(a);
    const idxB = CATEGORY_ORDER.indexOf(b);
    if (idxA !== -1 && idxB !== -1) return idxA - idxB;
    if (idxA !== -1) return -1;
    if (idxB !== -1) return 1;
    return a.localeCompare(b);
  });

  return (
    <section className="admin-settings-tab">
      <div className="admin-settings-bar">
        <div className="admin-settings-status">
          {hasChanges ? (
            <span className="admin-dirty-pill">
              {dict.admin?.unsavedChanges || "Unsaved changes"} ({changedKeys.length})
            </span>
          ) : saveSuccess ? (
            <span className="admin-success-msg">
              <CheckCircle2 className="w-4 h-4" />
              <span>{dict.admin?.saveSuccess || "Saved!"}</span>
            </span>
          ) : (
            <span className="admin-muted admin-status-hint">
              {dict.admin?.noChanges || "Up to date"}
            </span>
          )}
          {saveError && <span className="admin-error-msg">{saveError}</span>}
        </div>

        <div className="admin-settings-actions">
          {hasChanges && (
            <button
              type="button"
              className="admin-btn admin-btn-ghost"
              onClick={handleDiscard}
              disabled={isUpdating}
            >
              <RotateCcw className="w-4 h-4" />
              <span>{dict.admin?.resetChanges || "Discard"}</span>
            </button>
          )}
          <button
            type="button"
            className="admin-btn admin-btn-primary admin-save-btn"
            onClick={handleSave}
            disabled={isUpdating || !hasChanges}
          >
            <Save className="w-4 h-4" />
            <span>
              {isUpdating
                ? dict.admin?.saving || "Saving..."
                : dict.admin?.saveBtn || "Save Settings"}
            </span>
          </button>
        </div>
      </div>

      <div className="admin-settings-groups">
        {sortedGroupKeys.map((groupKey) => {
          const group = groups[groupKey];
          return (
            <div
              key={groupKey}
              className={`admin-settings-group ${
                group.isKillSwitch ? "admin-kill-switches" : ""
              }`}
            >
              <div className="admin-group-header">
                {group.isKillSwitch && <ShieldAlert className="w-4 h-4 admin-kill-icon" />}
                <h3>{group.title}</h3>
              </div>

              <div className="admin-settings-list">
                {group.items.map((setting) => {
                  const isBool = setting.type === "bool" || setting.type === "boolean";
                  const isNum = setting.type === "int" || setting.type === "float";
                  const isJson = setting.type === "json";
                  const isDirty = changedKeys.includes(setting.key);
                  const localizedDesc =
                    descriptionsMap[setting.key] || setting.description || "";

                  return (
                    <div
                      className={`admin-setting-item ${isDirty ? "is-dirty" : ""}`}
                      key={setting.key}
                    >
                      <div className="admin-setting-info">
                        <div className="admin-setting-title-row">
                          <span className="admin-setting-key">{setting.key}</span>
                          {setting.min !== undefined && setting.max !== undefined && (
                            <span className="admin-setting-range">
                              {setting.min}–{setting.max}
                            </span>
                          )}
                        </div>
                        <span className="admin-setting-desc">{localizedDesc}</span>
                      </div>

                      <div className="admin-setting-control">
                        {isBool ? (
                          <label className="admin-toggle">
                            <input
                              type="checkbox"
                              aria-label={setting.key}
                              checked={Boolean(localSettings[setting.key])}
                              onChange={(e) => handleChange(setting.key, e.target.checked)}
                            />
                            <span className="admin-slider"></span>
                          </label>
                        ) : isNum ? (
                          <input
                            type="number"
                            aria-label={setting.key}
                            className="admin-input-num"
                            step={setting.type === "float" ? "0.1" : "1"}
                            min={setting.min}
                            max={setting.max}
                            value={localSettings[setting.key] ?? ""}
                            onChange={(e) => {
                              const raw = e.target.value;
                              if (raw === "") {
                                handleChange(setting.key, "");
                                return;
                              }
                              const parsed =
                                setting.type === "float" ? parseFloat(raw) : parseInt(raw, 10);
                              if (!Number.isNaN(parsed)) {
                                handleChange(setting.key, parsed);
                              }
                            }}
                          />
                        ) : isJson ? (
                          <input
                            type="text"
                            aria-label={setting.key}
                            className="admin-input-json"
                            value={localSettings[setting.key] ?? ""}
                            onChange={(e) => handleChange(setting.key, e.target.value)}
                          />
                        ) : (
                          <input
                            type="text"
                            aria-label={setting.key}
                            className="admin-input-text"
                            value={localSettings[setting.key] ?? ""}
                            onChange={(e) => handleChange(setting.key, e.target.value)}
                          />
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
};

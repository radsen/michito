import React, { useState, useEffect } from "react";
import { useSelector } from "react-redux";
import { RootState } from "../../store";
import {
  useGetAdminSettingsQuery,
  useUpdateAdminSettingsMutation,
  AdminRuntimeSetting,
} from "../../store/api/michitoApi";

export const AdminSettingsTab: React.FC = () => {
  const { dict } = useSelector((state: RootState) => state.language);
  const { data, isLoading, error, refetch } = useGetAdminSettingsQuery();
  const [updateAdminSettings, { isLoading: isUpdating }] = useUpdateAdminSettingsMutation();
  const [localSettings, setLocalSettings] = useState<Record<string, any>>({});
  const [saveSuccess, setSaveSuccess] = useState(false);
  const [saveError, setSaveError] = useState("");

  useEffect(() => {
    if (data?.settings) {
      const initialSettings: Record<string, any> = {};
      data.settings.forEach((s) => {
        initialSettings[s.key] = s.value;
      });
      setLocalSettings(initialSettings);
    }
  }, [data]);

  const handleChange = (key: string, value: any) => {
    setLocalSettings((prev) => ({ ...prev, [key]: value }));
    setSaveSuccess(false);
    setSaveError("");
  };

  const handleSave = async () => {
    try {
      setSaveError("");
      await updateAdminSettings(localSettings).unwrap();
      setSaveSuccess(true);
      setTimeout(() => setSaveSuccess(false), 3000);
      refetch();
    } catch (err: any) {
      setSaveError(dict.admin?.saveError || "Failed to save settings.");
    }
  };

  if (isLoading) return <div className="admin-loading">{dict.common?.loading || "Loading..."}</div>;
  if (error) return <div className="admin-error">{dict.admin?.fetchError || "Error loading settings."}</div>;
  if (!data?.settings) return null;

  // Group settings
  const groups: Record<string, AdminRuntimeSetting[]> = {};
  data.settings.forEach((s) => {
    const g = s.group || "General";
    if (!groups[g]) groups[g] = [];
    groups[g].push(s);
  });

  return (
    <div className="admin-settings-tab">
      <div className="admin-settings-actions">
        <button
          className="admin-save-btn"
          onClick={handleSave}
          disabled={isUpdating}
        >
          {isUpdating ? "..." : dict.admin?.saveBtn || "Save Settings"}
        </button>
        {saveSuccess && <span className="admin-success-msg">{dict.admin?.saveSuccess || "Saved!"}</span>}
        {saveError && <span className="admin-error-msg">{saveError}</span>}
      </div>

      <div className="admin-settings-groups">
        {Object.keys(groups).sort((a, b) => (a === "Safety Kill-Switches" ? -1 : 1)).map((groupName) => (
          <div
            key={groupName}
            className={`admin-settings-group ${groupName === "Safety Kill-Switches" ? "admin-kill-switches" : ""}`}
          >
            <h3>{groupName}</h3>
            <div className="admin-settings-list">
              {groups[groupName].map((setting) => (
                <div className="admin-setting-item" key={setting.key}>
                  <div className="admin-setting-info">
                    <span className="admin-setting-key">{setting.key}</span>
                    <span className="admin-setting-desc">{setting.description}</span>
                  </div>
                  <div className="admin-setting-control">
                    {setting.type === "boolean" ? (
                      <label className="admin-toggle">
                        <input
                          type="checkbox"
                          checked={localSettings[setting.key] ?? false}
                          onChange={(e) => handleChange(setting.key, e.target.checked)}
                        />
                        <span className="admin-slider"></span>
                      </label>
                    ) : setting.type === "int" || setting.type === "float" ? (
                      <input
                        type="number"
                        step={setting.type === "float" ? "0.01" : "1"}
                        value={localSettings[setting.key] ?? ""}
                        onChange={(e) =>
                          handleChange(
                            setting.key,
                            setting.type === "float" ? parseFloat(e.target.value) : parseInt(e.target.value, 10)
                          )
                        }
                      />
                    ) : (
                      <input
                        type="text"
                        value={localSettings[setting.key] ?? ""}
                        onChange={(e) => handleChange(setting.key, e.target.value)}
                      />
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
};

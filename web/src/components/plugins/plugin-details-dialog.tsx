import { Badge, Group, Modal, SimpleGrid, Stack, Tabs, Text } from "@mantine/core";
import { useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import type { PluginResponse } from "@/client/types.gen";
import { hasConfigurableFields } from "@/components/plugins/plugin-schema";
import type { JSONSchemaObject } from "@/components/schema-form/schema";
import { SchemaForm } from "@/components/schema-form/schema-form";

type DetailTab = "overview" | "settings";

interface PluginDetailsDialogProps {
  plugin: PluginResponse;
  schema: JSONSchemaObject;
  opened: boolean;
  initialTab?: DetailTab;
  onClose: () => void;
  onSave: (config: Record<string, unknown>) => void;
  saving: boolean;
}

function InfoRow({
  label,
  value,
  mono = false,
}: {
  label: string;
  value: ReactNode;
  mono?: boolean;
}) {
  return (
    <Stack gap={2}>
      <Text size="xs" c="dimmed">
        {label}
      </Text>
      <Text size="sm" ff={mono ? "monospace" : undefined} style={{ wordBreak: "break-word" }}>
        {value}
      </Text>
    </Stack>
  );
}

/**
 * 插件详情: 概览与设置分成两个 tab. 即使插件没有声明配置字段也保留设置 tab,
 * 显示空状态, 这样用户不需要猜插件是否有配置入口.
 */
export function PluginDetailsDialog({
  plugin,
  schema,
  opened,
  initialTab = "settings",
  onClose,
  onSave,
  saving,
}: PluginDetailsDialogProps) {
  const { t } = useTranslation(["plugins", "settings"]);
  const [tab, setTab] = useState<DetailTab>(initialTab);
  const descriptor = plugin.descriptor;
  const enabled = plugin.config.enabled ?? true;
  const contentTypes = descriptor.content_types ?? [];
  const capabilities = descriptor.capabilities ?? [];
  const urls = descriptor.urls ?? [];
  const configurable = hasConfigurableFields(schema);

  return (
    <Modal
      opened={opened}
      onClose={onClose}
      title={descriptor.name}
      size="56rem"
      centered
      styles={{ body: { paddingBottom: tab === "settings" && configurable ? 88 : undefined } }}
    >
      <Tabs value={tab} onChange={(value) => setTab(value as DetailTab)} keepMounted={false}>
        <Tabs.List>
          <Tabs.Tab value="overview">{t("overview")}</Tabs.Tab>
          <Tabs.Tab value="settings">{t("settingsTab")}</Tabs.Tab>
        </Tabs.List>

        <Tabs.Panel value="overview" pt="md">
          <Stack gap="lg">
            <Group gap="xs">
              <Badge size="sm" variant="light" color={enabled ? "teal" : "gray"}>
                {enabled ? t("enabledState") : t("disabledState")}
              </Badge>
              {contentTypes.map((type) => (
                <Badge key={`type-${type}`} size="sm" variant="light" color="grape">
                  {t(`contentTypes.${type}`, { defaultValue: type })}
                </Badge>
              ))}
              {capabilities.map((capability) => (
                <Badge key={`capability-${capability}`} size="sm" variant="light" color="blue">
                  {t(`capabilities.${capability}`, { defaultValue: capability })}
                </Badge>
              ))}
            </Group>

            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md">
              <InfoRow label={t("id")} value={descriptor.id} mono />
              <InfoRow
                label={t("version")}
                value={descriptor.version ? `v${descriptor.version}` : "—"}
              />
              <InfoRow
                label={t("applicableTypes")}
                value={
                  contentTypes.length > 0
                    ? contentTypes
                        .map((type) => t(`contentTypes.${type}`, { defaultValue: type }))
                        .join("、")
                    : "—"
                }
              />
              <InfoRow
                label={t("capabilitiesLabel")}
                value={
                  capabilities.length > 0
                    ? capabilities
                        .map((capability) =>
                          t(`capabilities.${capability}`, { defaultValue: capability }),
                        )
                        .join("、")
                    : "—"
                }
              />
              <InfoRow
                label={t("urlsLabel")}
                value={urls.length > 0 ? urls.join("\n") : "—"}
                mono
              />
              {plugin.path ? <InfoRow label={t("path")} value={plugin.path} mono /> : null}
            </SimpleGrid>
          </Stack>
        </Tabs.Panel>

        <Tabs.Panel value="settings" pt="md">
          {configurable ? (
            <SchemaForm
              schema={schema}
              prefix="pluginConfig"
              // 配置直接取列表数据: 保存会失效并重新取回列表, 再次打开弹窗必须看到新值.
              values={plugin.config.config ?? {}}
              i18nPrefix="settings:fields"
              actionsPlacement="affix"
              submitLabel={t("save")}
              onSave={onSave}
              saving={saving}
            />
          ) : (
            <Text size="sm" c="dimmed">
              {t("noConfig")}
            </Text>
          )}
        </Tabs.Panel>
      </Tabs>
    </Modal>
  );
}

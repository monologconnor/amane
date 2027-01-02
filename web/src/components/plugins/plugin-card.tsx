import { Badge, Button, Card, Group, Stack, Switch, Text } from "@mantine/core";
import { IconSettings, IconTrash } from "@tabler/icons-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import type { PluginResponse } from "@/client/types.gen";
import { PluginDetailsDialog } from "@/components/plugins/plugin-details-dialog";
import { resolvePluginSchema } from "@/components/plugins/plugin-schema";
import { useUninstallPlugin, useUpdatePlugin } from "@/hooks/use-plugins";
import { confirm } from "@/lib/confirm";

/**
 * 一个插件一张卡片. 适用类型与能力都以标签铺开; 设置入口常驻,
 * 没有配置项的插件也可以在详情里看到空状态说明.
 */
export function PluginCard({ plugin }: { plugin: PluginResponse }) {
  const { t } = useTranslation(["plugins", "common"]);
  const mutation = useUpdatePlugin();
  const uninstall = useUninstallPlugin();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const schema = resolvePluginSchema(plugin.config_schema);
  const config = plugin.config.config ?? {};
  const enabled = plugin.config.enabled ?? true;
  const pending = mutation.isPending || uninstall.isPending;
  const contentTypes = plugin.descriptor.content_types ?? [];
  const capabilities = plugin.descriptor.capabilities ?? [];

  const update = (
    nextConfig: Record<string, unknown>,
    options?: { enabled?: boolean; onSuccess?: () => void },
  ) => {
    mutation.mutate(
      {
        path: { plugin_id: plugin.descriptor.id },
        body: { enabled: options?.enabled ?? enabled, config: nextConfig },
      },
      { onSuccess: options?.onSuccess },
    );
  };

  const handleUninstall = async () => {
    const ok = await confirm({
      title: t("uninstall"),
      message: t("uninstallConfirm", {
        name: plugin.descriptor.name,
        id: plugin.descriptor.id,
      }),
      confirmLabel: t("common:actions.delete"),
    });
    if (!ok) return;
    uninstall.mutate({ path: { plugin_id: plugin.descriptor.id } });
  };

  return (
    <Card withBorder radius="md" padding="md" style={{ opacity: enabled ? 1 : 0.65 }}>
      <Stack gap="xs" h="100%">
        <Group justify="space-between" align="flex-start" gap="xs" wrap="nowrap">
          <Stack gap={2} style={{ minWidth: 0 }}>
            <Text fw={600} lineClamp={2}>
              {plugin.descriptor.name}
              {plugin.descriptor.version ? (
                <Text span size="xs" c="dimmed" ml={6}>
                  v{plugin.descriptor.version}
                </Text>
              ) : null}
            </Text>
            <Text size="xs" c="dimmed" ff="monospace" lineClamp={1}>
              {plugin.descriptor.id}
            </Text>
          </Stack>
          <Switch
            size="sm"
            checked={enabled}
            onChange={(event) => update(config, { enabled: event.currentTarget.checked })}
            disabled={pending}
            aria-label={t("enabled")}
          />
        </Group>

        <Group gap={4}>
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

        <Group gap="xs" justify="flex-end" mt="auto">
          <Button
            variant="subtle"
            size="xs"
            leftSection={<IconSettings size={14} />}
            onClick={() => setSettingsOpen(true)}
            disabled={pending}
          >
            {t("settings")}
          </Button>
          <Button
            variant="subtle"
            color="red"
            size="xs"
            leftSection={<IconTrash size={14} />}
            onClick={() => void handleUninstall()}
            disabled={pending}
            loading={uninstall.isPending}
          >
            {t("uninstall")}
          </Button>
        </Group>
      </Stack>

      {/* 关闭时卸载: 表单状态与初值随列表数据一并重建, 再次打开看到的是保存后的配置. */}
      {settingsOpen ? (
        <PluginDetailsDialog
          plugin={plugin}
          schema={schema}
          opened={settingsOpen}
          initialTab="settings"
          onClose={() => setSettingsOpen(false)}
          onSave={(nextConfig) => update(nextConfig, { onSuccess: () => setSettingsOpen(false) })}
          saving={pending}
        />
      ) : null}
    </Card>
  );
}

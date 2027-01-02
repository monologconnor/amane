import { Button, Checkbox, Group, Stack } from "@mantine/core";
import { IconPlus } from "@tabler/icons-react";
import type { AnyFieldApi } from "@tanstack/react-form";
import { useNarrowViewport } from "@/hooks/use-narrow-viewport";
import { useEnumI18n } from "../hooks";
import type { ArrayFieldProps, EnumSchema } from "../schema";
import { isOrdered } from "../schema";
import { DraggableChips } from "./draggable-chips";
import { FieldChrome } from "./field-chrome";

export function EnumArrayField({
  name,
  label,
  description,
  schema,
  itemSchema,
  form,
  i18nPath,
  i18nPrefix,
  variant,
}: ArrayFieldProps<EnumSchema>) {
  const enumValues: (string | number)[] = itemSchema.enum;
  const ordered = isOrdered(schema);
  const getOptionLabel = useEnumI18n(i18nPath, i18nPrefix);
  // 触屏设备无法执行 HTML5 拖拽, 窄屏改由上移 / 下移按钮调整顺序.
  const narrow = useNarrowViewport();

  return (
    <form.Field name={name}>
      {(field: AnyFieldApi) => {
        const selected = (field.state.value as (string | number)[]) ?? [];
        // 已禁用插件已从 schema enum 中剔除, 但历史配置里可能仍有它. 渲染时隐藏,
        // 回写时追加在可见项之后保留, 重新启用插件后原值会重新出现.
        const visibleSelected = selected.filter((item) => enumValues.includes(item));
        const hiddenSelected = selected.filter((item) => !enumValues.includes(item));
        const visibleSelectedSet = new Set(visibleSelected);
        const commitVisible = (nextVisible: (string | number)[]) => {
          field.handleChange([...nextVisible, ...hiddenSelected]);
        };

        const control = ordered ? (
          // x-ordered mode: DraggableChips for selected items + add buttons for unselected
          <Stack gap={6}>
            <DraggableChips
              items={visibleSelected}
              getKey={(item) => String(item)}
              getLabel={(item) => {
                const idx = enumValues.indexOf(item);
                return getOptionLabel(item, idx, itemSchema);
              }}
              onChange={commitVisible}
              onDelete={(item) => commitVisible(visibleSelected.filter((v) => v !== item))}
              onMove={narrow ? commitVisible : undefined}
            />
            {enumValues.some((v) => !visibleSelectedSet.has(v)) && (
              <Group gap={6} wrap="wrap">
                {enumValues
                  .filter((v) => !visibleSelectedSet.has(v))
                  .map((opt) => {
                    const idx = enumValues.indexOf(opt);
                    return (
                      <Button
                        key={opt}
                        type="button"
                        size="compact-xs"
                        variant="outline"
                        color="gray"
                        leftSection={<IconPlus size={12} />}
                        style={{ borderStyle: "dashed" }}
                        onClick={() => commitVisible([...visibleSelected, opt])}
                      >
                        {getOptionLabel(opt, idx, itemSchema)}
                      </Button>
                    );
                  })}
              </Group>
            )}
          </Stack>
        ) : (
          // Default mode: checkbox list
          <Group gap="sm" wrap="wrap">
            {enumValues.map((opt, i) => {
              const isChecked = visibleSelectedSet.has(opt);
              return (
                <Checkbox
                  key={opt}
                  label={getOptionLabel(opt, i, itemSchema)}
                  checked={isChecked}
                  onChange={(e) => {
                    const checked = e.currentTarget.checked;
                    const next = new Set(visibleSelectedSet);
                    if (checked) next.add(opt);
                    else next.delete(opt);
                    commitVisible(Array.from(next));
                  }}
                />
              );
            })}
          </Group>
        );

        return (
          <FieldChrome variant={variant} label={label} description={description}>
            {control}
          </FieldChrome>
        );
      }}
    </form.Field>
  );
}

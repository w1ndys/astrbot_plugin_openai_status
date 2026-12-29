// 订阅管理：通过完整 AstrBot 会话 ID 管理任意平台的主动推送目标。
import {
  Button,
  Card,
  Form,
  Input,
  Modal,
  Popconfirm,
  Space,
  Switch,
  Table,
  Typography,
  message,
} from "antd";
import type { TableProps } from "antd";
import { useEffect, useState } from "react";

import { formatTime } from "./api";
import type { Subscription, SubscriptionsResponse } from "./api";
import { apiGet, apiPost } from "./bridge";

type FormValues = {
  session: string;
  note: string;
  enabled: boolean;
};

// 桥接失败时将错误展示给操作者。
function errorText(error: unknown): string {
  return error instanceof Error ? error.message : "请求失败";
}

// 展示完整会话和别名，允许编辑目标、备注与开关。
export default function SubscriptionsView() {
  const [form] = Form.useForm<FormValues>();
  const [items, setItems] = useState<Subscription[]>([]);
  const [loading, setLoading] = useState(true);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Subscription | null>(null);
  const [saving, setSaving] = useState(false);
  const [togglingId, setTogglingId] = useState<number | null>(null);

  // 重新读取订阅与宿主别名。
  async function load() {
    setLoading(true);
    try {
      const data = await apiGet<SubscriptionsResponse>("subscriptions");
      setItems(data.subscriptions);
    } catch (error) {
      message.error(errorText(error));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, []);

  // 新订阅默认开启。
  function openCreate() {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({ session: "", note: "", enabled: true });
    setModalOpen(true);
  }

  // 回填完整会话，避免别名被保存为地址。
  function openEdit(record: Subscription) {
    setEditing(record);
    form.setFieldsValue({
      session: record.session,
      note: record.note,
      enabled: record.enabled,
    });
    setModalOpen(true);
  }

  // 保存后从服务器重新读取。
  async function submit() {
    const values = await form.validateFields();
    setSaving(true);
    try {
      // 编辑用原行号定位，可以安全地更改会话 ID。
      if (editing) {
        await apiPost(`subscriptions/${editing.id}/update`, values);
        message.success("订阅已保存");
      } else {
        // 新增的完整会话必须唯一。
        await apiPost("subscriptions", values);
        message.success("订阅已新增");
      }
      setModalOpen(false);
      await load();
    } catch (error) {
      message.error(errorText(error));
    } finally {
      setSaving(false);
    }
  }

  // 只在开关写入成功后更新列表。
  async function toggle(record: Subscription, checked: boolean) {
    setTogglingId(record.id);
    try {
      await apiPost(`subscriptions/${record.id}/update`, {
        session: record.session,
        note: record.note,
        enabled: checked,
      });
      setItems((prev) =>
        prev.map((item) => (item.id === record.id ? { ...item, enabled: checked } : item)),
      );
    } catch (error) {
      message.error(errorText(error));
    } finally {
      setTogglingId(null);
    }
  }

  // 删除时只提交行号。
  async function remove(id: number) {
    try {
      await apiPost(`subscriptions/${id}/delete`);
      message.success("订阅已删除");
      await load();
    } catch (error) {
      message.error(errorText(error));
    }
  }

  const columns: TableProps<Subscription>["columns"] = [
    { title: "ID", dataIndex: "id", width: 64 },
    {
      title: "会话",
      dataIndex: "display_name",
      width: 360,
      render: (_: string, record: Subscription) => (
        <Space orientation="vertical" size={0}>
          {record.display_name !== record.session && (
            <Typography.Text strong>{record.display_name}</Typography.Text>
          )}
          <Typography.Text className="session-id" type="secondary" copyable>
            {record.session}
          </Typography.Text>
        </Space>
      ),
    },
    { title: "备注", dataIndex: "note", render: (value: string) => value || "-" },
    {
      title: "启用",
      dataIndex: "enabled",
      width: 90,
      render: (_: boolean, record: Subscription) => (
        <Switch
          checked={record.enabled}
          loading={togglingId === record.id}
          onChange={(checked) => void toggle(record, checked)}
        />
      ),
    },
    {
      title: "创建时间",
      dataIndex: "created_at",
      width: 180,
      render: (value: string) => formatTime(value),
    },
    {
      title: "操作",
      width: 140,
      render: (_: unknown, record: Subscription) => (
        <Space>
          <Button type="link" onClick={() => openEdit(record)}>
            编辑
          </Button>
          <Popconfirm title="删除这条订阅？" onConfirm={() => void remove(record.id)}>
            <Button type="link" danger>
              删除
            </Button>
          </Popconfirm>
        </Space>
      ),
    },
  ];

  return (
    <>
      <Card
        title="订阅管理"
        extra={
          <Button type="primary" onClick={openCreate}>
            新增订阅
          </Button>
        }
      >
        <Table
          rowKey="id"
          columns={columns}
          dataSource={items}
          loading={loading}
          pagination={false}
          scroll={{ x: 1100 }}
        />
      </Card>
      <Modal
        title={editing ? "编辑订阅" : "新增订阅"}
        open={modalOpen}
        onOk={() => void submit()}
        confirmLoading={saving}
        onCancel={() => setModalOpen(false)}
      >
        <Form form={form} layout="vertical">
          <Form.Item
            label="AstrBot 会话 ID"
            name="session"
            rules={[{ required: true, message: "填完整会话 ID" }]}
            extra="粘贴完整会话 ID，例如 snowluma:GroupMessage:123456 或 lark:FriendMessage:ou_xxx。"
          >
            <Input maxLength={512} placeholder="实例ID:消息类型:会话ID" />
          </Form.Item>
          <Form.Item name="note" label="备注">
            <Input placeholder="用于在页面上辨认这个会话" />
          </Form.Item>
          <Form.Item name="enabled" label="启用" valuePropName="checked">
            <Switch />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}

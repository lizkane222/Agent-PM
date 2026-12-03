import { z } from "zod";
export declare const IsoDateStringSchema: z.ZodString;
export declare const IsoDateOnlySchema: z.ZodString;
export declare const TokenPairSchema: z.ZodObject<{
    access: z.ZodString;
    refresh: z.ZodString;
}, z.core.$strip>;
export declare const AuthUserSchema: z.ZodObject<{
    id: z.ZodNumber;
    username: z.ZodString;
    email: z.ZodString;
}, z.core.$strip>;
export declare const TitleRoleSchema: z.ZodEnum<{
    SA: "SA";
    PM: "PM";
    CSM: "CSM";
    MA: "MA";
    TAM: "TAM";
    AE: "AE";
    ENG: "ENG";
    other: "other";
}>;
export declare const AttendeeSchema: z.ZodObject<{
    email: z.ZodString;
    displayName: z.ZodOptional<z.ZodString>;
    responseStatus: z.ZodEnum<{
        accepted: "accepted";
        declined: "declined";
        tentative: "tentative";
        needsAction: "needsAction";
    }>;
}, z.core.$strip>;
export declare const RsvpStatusSchema: z.ZodEnum<{
    accepted: "accepted";
    declined: "declined";
    tentative: "tentative";
    needsAction: "needsAction";
    unknown: "unknown";
}>;
export declare const CalendarEventStatusSchema: z.ZodEnum<{
    tentative: "tentative";
    confirmed: "confirmed";
    cancelled: "cancelled";
}>;
export declare const CalendarEventSchema: z.ZodObject<{
    id: z.ZodNumber;
    owner: z.ZodNumber;
    owner_username: z.ZodString;
    account: z.ZodNullable<z.ZodNumber>;
    account_name: z.ZodNullable<z.ZodString>;
    google_event_id: z.ZodString;
    title: z.ZodString;
    description: z.ZodString;
    location: z.ZodString;
    start_datetime: z.ZodString;
    end_datetime: z.ZodString;
    all_day: z.ZodBoolean;
    status: z.ZodEnum<{
        tentative: "tentative";
        confirmed: "confirmed";
        cancelled: "cancelled";
    }>;
    attendees: z.ZodArray<z.ZodObject<{
        email: z.ZodString;
        displayName: z.ZodOptional<z.ZodString>;
        responseStatus: z.ZodEnum<{
            accepted: "accepted";
            declined: "declined";
            tentative: "tentative";
            needsAction: "needsAction";
        }>;
    }, z.core.$strip>>;
    meet_link: z.ZodString;
    calendar_id: z.ZodString;
    is_synced: z.ZodBoolean;
    agentpm_airtable_id: z.ZodString;
    created_at: z.ZodString;
    updated_at: z.ZodString;
}, z.core.$strip>;
export declare const AirtableActionItemStatusSchema: z.ZodEnum<{
    Open: "Open";
    "In Progress": "In Progress";
    Done: "Done";
    Blocked: "Blocked";
}>;
export declare const AirtableActionItemPrioritySchema: z.ZodEnum<{
    Low: "Low";
    Medium: "Medium";
    High: "High";
    Critical: "Critical";
}>;
export declare const ActionItemAttachmentSchema: z.ZodObject<{
    id: z.ZodNumber;
    action_item: z.ZodNumber;
    artifact_type: z.ZodEnum<{
        link: "link";
        file: "file";
    }>;
    name: z.ZodString;
    url: z.ZodNullable<z.ZodString>;
    file_url: z.ZodNullable<z.ZodString>;
    mime_type: z.ZodString;
    file_size: z.ZodNullable<z.ZodNumber>;
    uploaded_by: z.ZodNullable<z.ZodNumber>;
    uploaded_by_username: z.ZodNullable<z.ZodString>;
    created_at: z.ZodString;
    updated_at: z.ZodString;
}, z.core.$strip>;
export declare const ActionItemDependencySchema: z.ZodObject<{
    id: z.ZodNumber;
    airtable_id: z.ZodString;
    task: z.ZodString;
    status: z.ZodEnum<{
        Open: "Open";
        "In Progress": "In Progress";
        Done: "Done";
        Blocked: "Blocked";
    }>;
}, z.core.$strip>;
export declare const AirtableActionItemSchema: z.ZodObject<{
    id: z.ZodNumber;
    airtable_id: z.ZodString;
    account: z.ZodNullable<z.ZodNumber>;
    account_name: z.ZodNullable<z.ZodString>;
    task: z.ZodString;
    task_details: z.ZodString;
    status: z.ZodEnum<{
        Open: "Open";
        "In Progress": "In Progress";
        Done: "Done";
        Blocked: "Blocked";
    }>;
    priority: z.ZodEnum<{
        Low: "Low";
        Medium: "Medium";
        High: "High";
        Critical: "Critical";
    }>;
    due_date: z.ZodNullable<z.ZodString>;
    estimated_time: z.ZodNumber;
    time_spent: z.ZodNumber;
    prep_time: z.ZodNumber;
    slack_thread_url: z.ZodString;
    salesforce_task_id: z.ZodString;
    assignee_airtable_id: z.ZodString;
    assignee_name: z.ZodString;
    reminder: z.ZodNullable<z.ZodNumber>;
    reminder_id: z.ZodNullable<z.ZodNumber>;
    reminder_due_at: z.ZodNullable<z.ZodString>;
    reminder_status: z.ZodNullable<z.ZodString>;
    linked_meeting: z.ZodNullable<z.ZodNumber>;
    linked_meeting_name: z.ZodNullable<z.ZodString>;
    created_at: z.ZodString;
    updated_at: z.ZodString;
    marked_done_at: z.ZodNullable<z.ZodString>;
    last_synced: z.ZodString;
    attachments: z.ZodOptional<z.ZodArray<z.ZodObject<{
        id: z.ZodNumber;
        action_item: z.ZodNumber;
        artifact_type: z.ZodEnum<{
            link: "link";
            file: "file";
        }>;
        name: z.ZodString;
        url: z.ZodNullable<z.ZodString>;
        file_url: z.ZodNullable<z.ZodString>;
        mime_type: z.ZodString;
        file_size: z.ZodNullable<z.ZodNumber>;
        uploaded_by: z.ZodNullable<z.ZodNumber>;
        uploaded_by_username: z.ZodNullable<z.ZodString>;
        created_at: z.ZodString;
        updated_at: z.ZodString;
    }, z.core.$strip>>>;
    waiting_on: z.ZodOptional<z.ZodArray<z.ZodObject<{
        id: z.ZodNumber;
        airtable_id: z.ZodString;
        task: z.ZodString;
        status: z.ZodEnum<{
            Open: "Open";
            "In Progress": "In Progress";
            Done: "Done";
            Blocked: "Blocked";
        }>;
    }, z.core.$strip>>>;
}, z.core.$strip>;
export declare const ReminderStatusSchema: z.ZodEnum<{
    pending: "pending";
    dismissed: "dismissed";
    sent: "sent";
    snoozed: "snoozed";
}>;
export declare const ReminderResourceTypeSchema: z.ZodEnum<{
    account: "account";
    calendar_event: "calendar_event";
    action_item: "action_item";
    task: "task";
    general: "general";
}>;
export declare const ReminderSchema: z.ZodObject<{
    id: z.ZodNumber;
    created_by: z.ZodNumber;
    created_by_username: z.ZodString;
    title: z.ZodString;
    body: z.ZodString;
    resource_type: z.ZodEnum<{
        account: "account";
        calendar_event: "calendar_event";
        action_item: "action_item";
        task: "task";
        general: "general";
    }>;
    resource_id: z.ZodNullable<z.ZodNumber>;
    resource_label: z.ZodString;
    due_at: z.ZodString;
    notify_in_app: z.ZodBoolean;
    notify_slack: z.ZodBoolean;
    notify_push: z.ZodBoolean;
    notify_sms: z.ZodBoolean;
    status: z.ZodEnum<{
        pending: "pending";
        dismissed: "dismissed";
        sent: "sent";
        snoozed: "snoozed";
    }>;
    created_at: z.ZodString;
    updated_at: z.ZodString;
}, z.core.$strip>;
export declare const NotificationDefaultsSchema: z.ZodObject<{
    notify_default_in_app: z.ZodBoolean;
    notify_default_slack: z.ZodBoolean;
    notify_default_push: z.ZodBoolean;
    notify_default_sms: z.ZodBoolean;
}, z.core.$strip>;
export declare const AccountStatusSchema: z.ZodEnum<{
    active: "active";
    prospect: "prospect";
    inactive: "inactive";
    churned: "churned";
}>;
export declare const AccountSchema: z.ZodObject<{
    id: z.ZodNumber;
    company_name: z.ZodString;
    airtable_id: z.ZodString;
    website: z.ZodString;
    industry: z.ZodString;
    status: z.ZodEnum<{
        active: "active";
        prospect: "prospect";
        inactive: "inactive";
        churned: "churned";
    }>;
    arr: z.ZodNullable<z.ZodString>;
    owner: z.ZodNullable<z.ZodNumber>;
    owner_username: z.ZodNullable<z.ZodString>;
    primary_contact: z.ZodNullable<z.ZodNumber>;
    primary_contact_name: z.ZodNullable<z.ZodString>;
    team_members: z.ZodArray<z.ZodObject<{
        id: z.ZodNumber;
        full_name: z.ZodString;
        title: z.ZodString;
        email: z.ZodString;
        avatar_url: z.ZodString;
        slack_handle: z.ZodString;
    }, z.core.$strip>>;
    notes_count: z.ZodNumber;
    created_by: z.ZodNullable<z.ZodNumber>;
    created_at: z.ZodString;
    updated_at: z.ZodString;
}, z.core.$strip>;
export declare const ClaudeSkillStatusSchema: z.ZodEnum<{
    pending_review: "pending_review";
    reviewing: "reviewing";
    approved: "approved";
    rejected: "rejected";
    disabled: "disabled";
}>;
export declare const AgentSkillStatusSchema: z.ZodEnum<{
    pending_review: "pending_review";
    approved: "approved";
    rejected: "rejected";
    draft: "draft";
}>;
export declare const AgentSkillVisibilitySchema: z.ZodEnum<{
    private: "private";
    team: "team";
    public: "public";
}>;
export declare const CanvasNodeSchema: z.ZodType<{
    id: string;
    type: string;
    props: Record<string, unknown>;
    children: unknown[];
}>;
export declare const ExportItemTypeSchema: z.ZodEnum<{
    account: "account";
    calendar_event: "calendar_event";
    action_item: "action_item";
    reminder: "reminder";
    team_member: "team_member";
    note: "note";
}>;
export declare const ExportItemSchema: z.ZodObject<{
    id: z.ZodString;
    type: z.ZodEnum<{
        account: "account";
        calendar_event: "calendar_event";
        action_item: "action_item";
        reminder: "reminder";
        team_member: "team_member";
        note: "note";
    }>;
    label: z.ZodString;
    summary: z.ZodString;
    content: z.ZodString;
    accountId: z.ZodOptional<z.ZodNumber>;
    accountName: z.ZodOptional<z.ZodString>;
}, z.core.$strip>;
export declare const LogCategorySchema: z.ZodEnum<{
    account: "account";
    action_item: "action_item";
    team: "team";
    calendar: "calendar";
}>;
export declare const LogResourceSchema: z.ZodObject<{
    type: z.ZodEnum<{
        account: "account";
        calendar_event: "calendar_event";
        action_item: "action_item";
        reminder: "reminder";
    }>;
    id: z.ZodUnion<readonly [z.ZodNumber, z.ZodString]>;
}, z.core.$strip>;
export declare const LogEntrySchema: z.ZodObject<{
    id: z.ZodString;
    ts: z.ZodNumber;
    category: z.ZodEnum<{
        account: "account";
        action_item: "action_item";
        team: "team";
        calendar: "calendar";
    }>;
    message: z.ZodString;
    links: z.ZodOptional<z.ZodArray<z.ZodObject<{
        label: z.ZodString;
        url: z.ZodString;
    }, z.core.$strip>>>;
    resource: z.ZodOptional<z.ZodObject<{
        type: z.ZodEnum<{
            account: "account";
            calendar_event: "calendar_event";
            action_item: "action_item";
            reminder: "reminder";
        }>;
        id: z.ZodUnion<readonly [z.ZodNumber, z.ZodString]>;
    }, z.core.$strip>>;
    restoreData: z.ZodOptional<z.ZodRecord<z.ZodString, z.ZodUnknown>>;
}, z.core.$strip>;
export declare function PaginatedResponseSchema<T extends z.ZodTypeAny>(itemSchema: T): z.ZodObject<{
    count: z.ZodNumber;
    next: z.ZodNullable<z.ZodString>;
    previous: z.ZodNullable<z.ZodString>;
    results: z.ZodArray<T>;
}, z.core.$strip>;
//# sourceMappingURL=schemas.d.ts.map
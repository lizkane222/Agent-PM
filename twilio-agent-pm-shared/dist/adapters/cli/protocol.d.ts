import { z } from "zod";
export declare const CommandNameSchema: z.ZodEnum<{
    getTitleRole: "getTitleRole";
    dueDateGroup: "dueDateGroup";
    getRsvp: "getRsvp";
    fileIcon: "fileIcon";
    attachLinkIcon: "attachLinkIcon";
    fmtBytes: "fmtBytes";
    fmtTime: "fmtTime";
    formatArr: "formatArr";
    calendarEventDisplay: "calendarEventDisplay";
    matchResourceLabel: "matchResourceLabel";
    isTokenExpired: "isTokenExpired";
    toggleExportItem: "toggleExportItem";
    canvasFind: "canvasFind";
    canvasRemove: "canvasRemove";
    canvasReducer: "canvasReducer";
    claudeSkillTransition: "claudeSkillTransition";
    agentSkillTransition: "agentSkillTransition";
}>;
export type CommandName = z.infer<typeof CommandNameSchema>;
export declare const CommandEnvelopeSchema: z.ZodObject<{
    command: z.ZodEnum<{
        getTitleRole: "getTitleRole";
        dueDateGroup: "dueDateGroup";
        getRsvp: "getRsvp";
        fileIcon: "fileIcon";
        attachLinkIcon: "attachLinkIcon";
        fmtBytes: "fmtBytes";
        fmtTime: "fmtTime";
        formatArr: "formatArr";
        calendarEventDisplay: "calendarEventDisplay";
        matchResourceLabel: "matchResourceLabel";
        isTokenExpired: "isTokenExpired";
        toggleExportItem: "toggleExportItem";
        canvasFind: "canvasFind";
        canvasRemove: "canvasRemove";
        canvasReducer: "canvasReducer";
        claudeSkillTransition: "claudeSkillTransition";
        agentSkillTransition: "agentSkillTransition";
    }>;
    outputPath: z.ZodString;
    payload: z.ZodRecord<z.ZodString, z.ZodUnknown>;
}, z.core.$strip>;
export type CommandEnvelope = z.infer<typeof CommandEnvelopeSchema>;
export interface StatusLine {
    ok: boolean;
    command: string;
    outputPath: string;
    errorMessage?: string;
}
export declare function statusLine(fields: StatusLine): string;
//# sourceMappingURL=protocol.d.ts.map
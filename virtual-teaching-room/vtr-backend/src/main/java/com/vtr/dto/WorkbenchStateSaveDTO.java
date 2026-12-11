package com.vtr.dto;

import com.fasterxml.jackson.databind.JsonNode;
import lombok.Data;

import javax.validation.constraints.NotNull;
import javax.validation.constraints.Size;

/** 保存工作台状态：前端只提交整份 state + 自己看到的版本号。 */
@Data
public class WorkbenchStateSaveDTO {

    @NotNull(message = "工作台状态不能为空")
    private JsonNode state;

    /** 客户端当前持有的版本号。为 null 表示首次上传（服务端没有记录时才允许）。 */
    private Integer version;

    /** 前端数据结构版本。 */
    private Integer schemaVer;

    /** 首次入库的来源标记，例如 localStorage / v1.1。 */
    @Size(max = 32, message = "来源标记过长")
    private String migratedFrom;
}

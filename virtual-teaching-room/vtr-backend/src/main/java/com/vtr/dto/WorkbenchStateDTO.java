package com.vtr.dto;

import com.fasterxml.jackson.databind.JsonNode;
import lombok.Data;

/** 返回给工作台的状态与版本号。 */
@Data
public class WorkbenchStateDTO {

    private JsonNode state;
    private Integer version;
    private Integer schemaVer;
    private String updatedAt;
}

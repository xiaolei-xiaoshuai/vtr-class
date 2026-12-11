package com.vtr.vo;

import lombok.Data;

/** 工作台班级（镜像表）视图。 */
@Data
public class WorkbenchClassVO {

    private Long id;
    private String stateId;
    private String name;
    private String room;
    private Boolean headTeacher;
    private Integer sortOrder;
    private Integer studentCount;
}

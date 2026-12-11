package com.vtr.vo;

import lombok.Data;

/** 工作台学生（镜像表）视图。 */
@Data
public class WorkbenchStudentVO {

    private Long id;
    private Long classId;
    private String stateId;
    private String name;
    private String studentNo;
    private String gender;
    private Integer sortOrder;
}

package com.vtr.dto;

import lombok.Data;

/** 工作台加学生：{name, studentNo?, gender?}。 */
@Data
public class WorkbenchStudentAddDTO {

    private String name;

    private String studentNo;

    private String gender;
}

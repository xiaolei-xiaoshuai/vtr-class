package com.vtr.entity;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import org.springframework.data.annotation.CreatedDate;
import org.springframework.data.annotation.LastModifiedDate;
import org.springframework.data.jpa.domain.support.AuditingEntityListener;

import javax.persistence.*;
import java.time.LocalDateTime;

/**
 * 教师工作台里的「班级」镜像表。
 *
 * <p>工作台 UI 的唯一真相源仍然是 {@link TeacherWorkbenchState#getStateJson()}；
 * 这张表只是把 {@code state.classes[]} 拆出来，供 Agent 做结构化查询和写入。
 * 每次保存整份状态时按教师全量重建，因此这里的行 id 只在本轮内稳定，
 * {@code stateId} 保存的是前端 JSON 里的班级 id（例如 {@code c3}）。</p>
 */
@Data
@Entity
@Builder
@NoArgsConstructor
@AllArgsConstructor
@Table(name = "workbench_class",
        uniqueConstraints = {
                @UniqueConstraint(name = "uk_wb_class_teacher_name", columnNames = {"teacher_id", "name"}),
                @UniqueConstraint(name = "uk_wb_class_teacher_state", columnNames = {"teacher_id", "state_id"})
        })
@EntityListeners(AuditingEntityListener.class)
public class WorkbenchClass {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(name = "teacher_id", nullable = false)
    private Long teacherId;

    /** 前端 JSON 里 state.classes[].id，例如 c3 / cabc123。 */
    @Column(name = "state_id", length = 64)
    private String stateId;

    @Column(nullable = false, length = 60)
    private String name;

    @Column(length = 60)
    private String room;

    /** 是否班主任班：对应 state.settings.hr。 */
    @Column(name = "is_head_teacher", nullable = false)
    private Boolean isHeadTeacher = Boolean.FALSE;

    @Column(name = "sort_order", nullable = false)
    private Integer sortOrder = 0;

    @CreatedDate
    @Column(name = "created_at", updatable = false)
    private LocalDateTime createdAt;

    @LastModifiedDate
    @Column(name = "updated_at")
    private LocalDateTime updatedAt;
}

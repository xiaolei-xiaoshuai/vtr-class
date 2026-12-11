package com.vtr.repository;

import com.vtr.entity.WorkbenchStudent;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Optional;

public interface WorkbenchStudentRepository extends JpaRepository<WorkbenchStudent, Long> {

    List<WorkbenchStudent> findByClassIdOrderBySortOrderAscIdAsc(Long classId);

    List<WorkbenchStudent> findByTeacherIdOrderByClassIdAscSortOrderAscIdAsc(Long teacherId);

    Optional<WorkbenchStudent> findByIdAndClassId(Long id, Long classId);

    Optional<WorkbenchStudent> findByClassIdAndStateId(Long classId, String stateId);

    List<WorkbenchStudent> findByStateId(String stateId);

    long countByClassId(Long classId);

    long countByTeacherId(Long teacherId);

    void deleteByTeacherId(Long teacherId);
}
